"""Every environment variable the bot reads, in one place.

Two rules make this worth centralising. Nothing outside this module calls
`os.getenv`, so the table in README.md has exactly one thing to stay true to.
And nothing is read at import: `settings()` builds the values on first use, so
importing any part of the package — a renderer, a parser, a test — costs
nothing and demands no environment.

`REQUIRED` names what the process cannot start without. `check()` enforces it
once, at startup, naming everything missing at once rather than failing on the
first one an hour into a shift. Everything else has a default, and an unset
`SPLUNK_URL`, `PROMETHEUS_URL` or `DEPLOYMENTS_REPO` means that capability is
simply off.

Anthropic credentials are deliberately absent: they are never read here, only
forwarded to the CLI subprocess by `claude.agent.PASSTHROUGH`.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

# Anchored to this file, not the working directory: a deployable is started by
# whatever supervises it, from wherever that happens to be.
PROMPTS = Path(__file__).resolve().parents[2] / "ai-prompts"

STATE = Path("/tmp/faultbot")


class ConfigError(RuntimeError):
    """The environment cannot start a bot. Raised only by `check()` and the parsers here."""


@dataclass(frozen=True, slots=True)
class Settings:
    """One immutable snapshot of the environment.

    Defaults are the real defaults: a `Settings()` with no arguments is what an
    empty environment produces, which is what makes it usable in a test.
    """

    # --- required; see REQUIRED and check() ---
    slack_bot_token: str = ""
    slack_app_token: str = ""

    # --- observability; unset means the matching tool is off ---
    splunk_url: str = ""  # api base, scheme included: https://splunk.internal:8089
    splunk_token: str = ""
    splunk_verify_ssl: bool = True
    splunk_web_url: str = ""  # search UI, a different host from the api
    prometheus_url: str = ""
    http_timeout: float = 60.0  # per query, both backends

    # --- the deploy record ---
    deployments_repo: str = ""
    deployments_file: str = "deployments.toml"

    # --- where things live on disk ---
    state_dir: Path = STATE
    prompts_dir: Path = PROMPTS

    # --- what an investigation does ---
    claude_model: str = "claude-opus-5"
    claude_max_turns: int = 30  # the only ceiling on what a run costs
    lookback_window_mins: float = 120.0
    dependency_depth: int = 2  # "the thing it calls, and the thing that calls"
    session_ttl: float = 3600.0  # seconds to keep an idle worktree
    max_concurrent: int = 10  # investigations at once; the rest queue

    @property
    def mirrors(self) -> Path:
        """Bare clones, one per repo, shared across investigations."""
        return self.state_dir / "mirrors"

    @property
    def worktrees(self) -> Path:
        """One checkout per investigation, sharing its mirror's objects."""
        return self.state_dir / "worktrees"

    @property
    def lookback(self) -> timedelta:
        return timedelta(minutes=self.lookback_window_mins)


# Variable -> attribute. The process refuses to start without these.
REQUIRED = {
    "SLACK_BOT_TOKEN": "slack_bot_token",
    "SLACK_APP_TOKEN": "slack_app_token",
}


def load(env: Mapping[str, str] | None = None) -> Settings:
    """Read one snapshot. Raises ConfigError on a value that will not parse."""
    e = os.environ if env is None else env
    return Settings(
        slack_bot_token=e.get("SLACK_BOT_TOKEN", ""),
        slack_app_token=e.get("SLACK_APP_TOKEN", ""),
        splunk_url=e.get("SPLUNK_URL", "").rstrip("/"),
        splunk_token=e.get("SPLUNK_TOKEN", ""),
        splunk_verify_ssl=e.get("SPLUNK_VERIFY_SSL", "1") != "0",
        splunk_web_url=e.get("SPLUNK_WEB_URL", "").rstrip("/"),
        prometheus_url=e.get("PROMETHEUS_URL", "").rstrip("/"),
        http_timeout=_parsed(e, "HTTP_TIMEOUT", 60.0, float),
        deployments_repo=e.get("DEPLOYMENTS_REPO", ""),
        deployments_file=e.get("DEPLOYMENTS_FILE") or "deployments.toml",
        state_dir=Path(e.get("STATE_DIR") or STATE),
        prompts_dir=Path(e.get("PROMPTS_DIR") or PROMPTS),
        claude_model=e.get("CLAUDE_MODEL") or "claude-opus-5",
        claude_max_turns=_parsed(e, "CLAUDE_MAX_TURNS", 30, int),
        lookback_window_mins=_parsed(e, "LOOKBACK_WINDOW_MINS", 120.0, float),
        dependency_depth=_parsed(e, "DEPENDENCY_DEPTH", 2, int),
        session_ttl=_parsed(e, "SESSION_TTL", 3600.0, float),
        max_concurrent=_parsed(e, "MAX_CONCURRENT", 10, int),
    )


_settings: Settings | None = None


def settings() -> Settings:
    """The environment, read once and kept. Changing it takes a restart."""
    global _settings
    if _settings is None:
        _settings = load()
    return _settings


def use(replacement: Settings | None) -> None:
    """Install a snapshot, or with None make the next `settings()` re-read the environment.

    For tests and for `demo/`; production reads the environment once and leaves it alone.
    """
    global _settings
    _settings = replacement


def check() -> None:
    """Fail before the first alert rather than during it.

    Everything missing is named at once: discovering a second missing token
    after fixing the first is a needless second restart.
    """
    current = settings()
    missing = [name for name, attr in REQUIRED.items() if not getattr(current, attr)]
    if missing:
        raise ConfigError(f"not set: {', '.join(missing)}")


def _parsed[T](env: Mapping[str, str], name: str, default: T, cast: Callable[[str], T]) -> T:
    """A number from the environment, or a startup failure naming the variable.

    A bare `int()` traceback names neither the variable nor the value, which is
    the only thing anyone needs to know to fix it.
    """
    raw = env.get(name)
    if not raw:
        return default
    try:
        return cast(raw)
    except ValueError:
        raise ConfigError(f"{name}={raw!r} is not a {cast.__name__}") from None
