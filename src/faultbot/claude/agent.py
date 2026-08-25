"""Running one Agent SDK query to completion.

`investigate()` and `follow_up()` are the same operation — build a prompt, run it, return an answer or a
failure — so they share `_run()` and differ only in the prompt. The prompts themselves live in `prompts.py`.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import NamedTuple

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    TextBlock,
    ToolUseBlock,
    query,
)

from .. import tools
from ..alert import Alert
from . import prompts, tool_guard

log = logging.getLogger(__name__)

MODEL = os.getenv("CLAUDE_MODEL", "claude-opus-5")

# The only ceiling on what one investigation costs. Lower it to cap spend at
# the price of shallower work; there is no token budget beyond this.
MAX_TURNS = int(os.getenv("CLAUDE_MAX_TURNS", "30"))

# Built-ins plus every observability tool. The MCP names come from the server
# rather than being restated, so a tool added there cannot end up registered
# but not permitted.
BUILTINS = ("Read", "Grep", "Glob", "Bash", "WebSearch")
TOOLS = [*BUILTINS, *tools.TOOL_NAMES]

# The same idea as `tools.CRUMB_ARGS`, for the built-ins this module enables:
# which argument says what the call was about.
BUILTIN_CRUMB_ARGS = {
    "Read": ("file_path",),
    "Grep": ("pattern",),
    "Glob": ("pattern",),
    "Bash": ("command",),
    "WebSearch": ("query",),
}

# What the CLI subprocess is allowed to see. It inherits os.environ otherwise,
# which would put SPLUNK_TOKEN and both Slack tokens inside reach of every
# Bash call the agent makes. The tools hold those credentials in this process
# and use them on the agent's behalf; the agent never needs them itself.
#
# Anthropic auth is the exception — the CLI cannot run without it, so it is
# passed through and protected by the path confinement in `tool_guard`.
PASSTHROUGH = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "TZ",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_PROFILE",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
)


def _env() -> dict[str, str]:
    return {name: os.environ[name] for name in PASSTHROUGH if name in os.environ}


CRUMB_WIDTH = 70


def _crumb(block: ToolUseBlock) -> str:
    """One line summarising a tool call, for the progress display.

    Which argument to show is declared beside each tool rather than listed
    here, so adding a tool cannot quietly degrade the progress line.
    """
    name = block.name.removeprefix(f"mcp__{tools.MCP_NAME}__")
    wanted = tools.CRUMB_ARGS.get(name) or BUILTIN_CRUMB_ARGS.get(name)
    if not wanted:
        return name

    args = block.input or {}
    said = next((str(args[key]) for key in wanted if args.get(key)), "")
    return f"{name.lower()}: {said[:CRUMB_WIDTH]}" if said else name.lower()


# Called with one crumb per tool call. `slack.app.Progress` implements it.
ProgressFn = Callable[[str], Awaitable[None]]


class Answer(NamedTuple):
    """What one run produced.

    `ok` false means `text` is why it failed rather than what it found — the
    caller shows either, so the flag is the only thing distinguishing them.
    """

    ok: bool
    text: str


async def investigate(
    alert: Alert,
    *,
    cwd: Path | None = None,
    progress: ProgressFn | None = None,
    unavailable: dict[str, str] | None = None,
) -> Answer:
    """Diagnose an alert. The reply is JSON, checked by `report.parse`."""
    return await _run(prompts.investigation(alert, unavailable), investigating=True, cwd=cwd, progress=progress)


async def follow_up(
    question: str,
    transcript: list[dict],
    *,
    cwd: Path | None = None,
    progress: ProgressFn | None = None,
) -> Answer:
    """Answer a question about an investigation already done. The reply is prose."""
    return await _run(prompts.followup(question, transcript), investigating=False, cwd=cwd, progress=progress)


async def _run(
    prompt: str,
    *,
    investigating: bool,
    cwd: Path | None,
    progress: ProgressFn | None,
) -> Answer:
    """Run one query to completion.

    `progress` is an async callable given a one-line crumb per tool call; failures in it are never fatal.
    """
    options = ClaudeAgentOptions(
        model=MODEL,
        system_prompt=prompts.system(investigating=investigating),
        max_turns=MAX_TURNS,
        cwd=str(cwd) if cwd else None,
        allowed_tools=TOOLS,
        hooks=tool_guard.hooks(cwd.resolve() if cwd else None),
        # Isolate from the operator's own Claude Code config — without this the
        # agent inherits whatever MCP servers and tools they happen to have.
        env=_env(),
        setting_sources=[],
        strict_mcp_config=True,
        mcp_servers={tools.MCP_NAME: tools.mcp_server},
    )

    texts: list[str] = []
    try:
        async for msg in query(prompt=prompt, options=options):
            if isinstance(msg, AssistantMessage):
                for block in msg.content:
                    if isinstance(block, TextBlock) and block.text.strip():
                        texts.append(block.text)
                    elif isinstance(block, ToolUseBlock) and progress:
                        await progress(_crumb(block))
            elif isinstance(msg, ResultMessage) and msg.is_error:
                return Answer(False, str(msg.result))
    except Exception as e:
        log.exception("query failed")
        return Answer(False, f"{type(e).__name__}: {e}")

    if not texts:
        return Answer(False, "the agent produced no output")
    return Answer(True, texts[-1])
