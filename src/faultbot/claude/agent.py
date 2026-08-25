"""One `ask()` that runs an Agent SDK query to completion.

Investigation and follow-up are the same operation — build a prompt, run it, return an answer or a failure —
so they differ only in the prompt, and the prompts themselves live in `prompts.py`.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Awaitable, Callable
from pathlib import Path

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
TOOLS = ["Read", "Grep", "Glob", "Bash", "WebSearch", *tools.TOOL_NAMES]


def _crumb(block: ToolUseBlock) -> str:
    """One line summarising a tool call, for the progress display."""
    name = block.name.removeprefix(f"mcp__{tools.MCP_NAME}__")
    args = block.input or {}
    if name in ("logs", "metrics", "topology", "deploys"):
        return f"{name}: {args.get('service') or args.get('query', '')}"
    if name in ("splunk_search", "promql"):
        return f"{name}: {str(args.get('spl') or args.get('query', ''))[:70]}"
    if name in ("Read", "Grep", "Glob"):
        return f"{name.lower()}: {args.get('file_path') or args.get('pattern', '')}"
    if name == "Bash":
        return f"bash: {str(args.get('command', ''))[:70]}"
    if name == "WebSearch":
        return f"search: {str(args.get('query', ''))[:60]}"
    return name


# Called with one crumb per tool call. `slack.app.Progress` implements it.
ProgressFn = Callable[[str], Awaitable[None]]


async def ask(
    *,
    alert: Alert | None = None,
    question: str = "",
    transcript: list[dict] | None = None,
    cwd: Path | None = None,
    progress: ProgressFn | None = None,
) -> tuple[bool, str]:
    """(ok, text).

    True -> text is the answer, False -> text is the reason. An investigation is `ask(alert=...)`; a follow-up
    is `ask(question=..., transcript=...)`. `progress` is an async callable given a one-line crumb per tool
    call; failures in it are never fatal.
    """
    if not transcript and alert is None:
        raise ValueError("ask() needs either an alert or a transcript")

    if transcript:
        prompt = prompts.followup(question, transcript)
    else:
        assert alert is not None
        prompt = prompts.investigation(alert)

    options = ClaudeAgentOptions(
        model=MODEL,
        system_prompt=prompts.system(investigating=alert is not None),
        max_turns=MAX_TURNS,
        cwd=str(cwd) if cwd else None,
        allowed_tools=TOOLS,
        hooks=tool_guard.HOOKS,
        # Isolate from the operator's own Claude Code config — without this the
        # agent inherits whatever MCP servers and tools they happen to have.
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
                return False, str(msg.result)
    except Exception as e:
        log.exception("query failed")
        return False, f"{type(e).__name__}: {e}"

    if not texts:
        return False, "the agent produced no output"
    return True, texts[-1]
