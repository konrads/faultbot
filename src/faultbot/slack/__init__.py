"""The Slack side: the socket connection, and everything the bot says."""

from __future__ import annotations

from .. import config

__all__ = ["run"]


def run() -> None:
    """Start the bot, after checking it can be started at all.

    `app` is imported here rather than at module level for two reasons: the
    environment is checked before anything reads it, and `slack.render` — which
    needs no credentials — stays importable without them.
    """
    try:
        config.check()
    except config.ConfigError as e:
        raise SystemExit(f"faultbot: {e}") from None

    from .app import run as _run

    _run()
