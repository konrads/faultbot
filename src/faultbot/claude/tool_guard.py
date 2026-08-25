"""Which tool calls the agent is allowed to make.

The policy is read-only, and it is enforced as a PreToolUse hook.

`allowed_tools` is a pre-approval list, not a sandbox — it means "do not prompt me", not "you may only do
these". This is the enforcement, and it lives apart from `agent.py` because it is policy rather than plumbing:
what the agent may touch is a decision to review on its own terms.

Three layers keep an investigation read-only: `allowed_tools`, this hook, and the scrubbed environment the
subprocess runs in. Run it in a container with the worktrees mounted read-only for a fourth.
"""

from __future__ import annotations

import re
from pathlib import Path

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
    r"^\s*(cd|cat|head|tail|less|wc|grep|rg|find|ls|tree|file|stat|sort|uniq|"
    r"cut|awk|sed\s+-n|jq|xargs\s+grep|echo|pwd|basename|dirname|nl|diff)\b"
)

# Any `>` is a redirect, so any `>` is a write. Pipes are fine.
MUTATING = re.compile(
    r"\b(rm|mv|cp|chmod|chown|kubectl|helm|docker|systemctl|curl|wget|nc|ssh|"
    r"scp|pip|npm|cargo|make|dd|truncate|tee)\b|>"
)

WRITE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")

# Tools that name a path. `allowed_tools` says which tools may run, never
# where they may look, so without this the agent can read `.env`, an ssh key,
# or a credentials file — anything the bot's own user can read.
PATH_ARGS = ("file_path", "path", "notebook_path")


# `&&`, `||`, `;` and `|` all start another command, so each side has to be
# judged on its own — otherwise a permitted first word licenses the rest of
# the line.
SEPARATORS = re.compile(r"&&|\|\||[;|\n]")

# Substitution can hide any command inside an apparently harmless one, and
# there is no honest way to read it without a shell parser.
SUBSTITUTION = re.compile(r"\$\(|`")


def outside(root: Path | None, path: str) -> bool:
    """Whether a path escapes the staged tree. No root allows everything."""
    if root is None:
        return False
    try:
        # expanduser first: `~/.aws/credentials` is not relative, and joining
        # it unexpanded would resolve to a harmless-looking path inside root.
        return not (root / Path(path).expanduser()).resolve().is_relative_to(root)
    except (OSError, ValueError, RuntimeError):
        return True


def refuses(tool: str, command: str, paths: tuple[str, ...] = (), root: Path | None = None) -> str:
    """Why this call is not allowed, or "" if it is."""
    if tool in WRITE_TOOLS:
        return f"{tool} mutates the source tree"

    for path in paths:
        if outside(root, path):
            return f"{path} is outside the source tree for this investigation"

    if tool != "Bash":
        return ""
    if SUBSTITUTION.search(command):
        return f"command substitution could hide anything: {command[:120]}"
    for part in SEPARATORS.split(command):
        reason = _refuses_command(part.strip())
        if reason:
            return reason

    # A permitted command still must not be aimed outside the tree: `cat` is
    # allowlisted, and `cat ~/.aws/credentials` would otherwise be fine.
    for word in command.split():
        if not word.startswith("-") and ("/" in word or word.startswith("~")) and outside(root, word):
            return f"{word} is outside the source tree for this investigation"
    return ""


def _refuses_command(command: str) -> str:
    """The same question, for one command with no separators left in it."""
    if not command:
        return ""
    if command.startswith("git "):
        # Look for a permitted subcommand anywhere in the line rather than
        # taking the first bare word: options carry values, and `git -C <dir>
        # diff` would otherwise be judged on the directory.
        words = command.split()[1:]
        if any(w in GIT_OK for w in words):
            return ""
        named = next((w for w in words if not w.startswith("-")), "")
        return f"git {named} is not a read-only subcommand"
    if MUTATING.search(command):
        return f"mutating or network command: {command[:120]}"
    if not READONLY.match(command):
        return f"not on the read-only allowlist: {command[:120]}"
    return ""


def hooks(root: Path | None) -> dict[HookEvent, list[HookMatcher]]:
    """PreToolUse hooks for one run, holding that run's source tree.

    Built per investigation rather than shared: two running at once have
    different trees, and a module-level root would let the later one decide
    what the earlier one may read.
    """

    async def hook(hook_input: HookInput, tool_use_id: str | None, context: HookContext) -> HookJSONOutput:
        # Registered under PreToolUse only, so this is the shape that arrives;
        # the callback signature has to accept every event the SDK delivers.
        event: PreToolUseHookInput = hook_input  # type: ignore[assignment]
        args = event.get("tool_input") or {}
        paths = tuple(str(args[name]) for name in PATH_ARGS if args.get(name))
        reason = refuses(event.get("tool_name", ""), args.get("command", ""), paths, root)
        if not reason:
            return {}
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": (
                    f"{reason}. This investigation is read-only and confined to its source "
                    f"tree — report what you would do instead of doing it."
                ),
            }
        }

    return {"PreToolUse": [HookMatcher(hooks=[hook])]}
