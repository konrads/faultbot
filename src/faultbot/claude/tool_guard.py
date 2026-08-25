"""Which tool calls the agent is allowed to make.

The policy is read-only, and it is enforced as a PreToolUse hook.

`allowed_tools` is a pre-approval list, not a sandbox — it means "do not prompt me", not "you may only do
these". This is the enforcement, and it lives apart from `agent.py` because it is policy rather than plumbing:
what the agent may touch is a decision to review on its own terms.

Run the process in a container with the worktrees read-only for a third layer.
"""

from __future__ import annotations

import re

from claude_agent_sdk import HookMatcher
from claude_agent_sdk.types import (
    HookContext,
    HookEvent,
    HookInput,
    HookJSONOutput,
    PreToolUseHookInput,
)

# git is allowed because diffing the deployed commit against the previous one
# is core to the job — but only the read-only subcommands.
GIT_OK = {"log", "diff", "show", "blame", "grep", "status", "rev-parse", "describe", "cat-file", "ls-files", "shortlog"}

READONLY = re.compile(
    r"^\s*(cat|head|tail|less|wc|grep|rg|find|ls|tree|file|stat|sort|uniq|"
    r"cut|awk|sed\s+-n|jq|xargs\s+grep|echo|pwd|basename|dirname|nl|diff)\b"
)

# Any `>` is a redirect, so any `>` is a write. Pipes are fine.
MUTATING = re.compile(
    r"\b(rm|mv|cp|chmod|chown|kubectl|helm|docker|systemctl|curl|wget|nc|ssh|"
    r"scp|pip|npm|cargo|make|dd|truncate|tee)\b|>"
)

WRITE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")

# `&&`, `||`, `;` and `|` all start another command, so each side has to be
# judged on its own — otherwise a permitted first word licenses the rest of
# the line.
SEPARATORS = re.compile(r"&&|\|\||[;|\n]")

# Substitution can hide any command inside an apparently harmless one, and
# there is no honest way to read it without a shell parser.
SUBSTITUTION = re.compile(r"\$\(|`")


def refuses(tool: str, command: str) -> str:
    """Why this call is not allowed, or "" if it is."""
    if tool in WRITE_TOOLS:
        return f"{tool} mutates the source tree"
    if tool != "Bash":
        return ""
    if SUBSTITUTION.search(command):
        return f"command substitution could hide anything: {command[:120]}"
    for part in SEPARATORS.split(command):
        reason = _refuses_command(part.strip())
        if reason:
            return reason
    return ""


def _refuses_command(command: str) -> str:
    """The same question, for one command with no separators left in it."""
    if not command:
        return ""
    if command.startswith("git "):
        words = command.split()[1:]
        sub = next((w for w in words if not w.startswith("-")), "")
        return "" if sub in GIT_OK else f"git {sub} is not read-only"
    if MUTATING.search(command):
        return f"mutating or network command: {command[:120]}"
    if not READONLY.match(command):
        return f"not on the read-only allowlist: {command[:120]}"
    return ""


async def _hook(hook_input: HookInput, tool_use_id: str | None, context: HookContext) -> HookJSONOutput:
    # Registered under PreToolUse only, so this is the shape that arrives; the
    # callback signature has to accept every event the SDK can deliver.
    event: PreToolUseHookInput = hook_input  # type: ignore[assignment]
    reason = refuses(event.get("tool_name", ""), (event.get("tool_input") or {}).get("command", ""))
    if not reason:
        return {}
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": f"{reason}. This investigation is read-only — report what you "
            f"would do instead of doing it.",
        }
    }


HOOKS: dict[HookEvent, list[HookMatcher]] = {
    "PreToolUse": [HookMatcher(hooks=[_hook])],
}
