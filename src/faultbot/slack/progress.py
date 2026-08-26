"""The in-flight message, edited as an investigation moves."""

from __future__ import annotations

import asyncio
import logging
import time

from . import render

log = logging.getLogger(__name__)


class Progress:
    """Edits one Slack message as the investigation moves.

    Coalescing, not queueing: `chat.update` rate-limits around 1/s, and stale crumbs are worse than none, so
    only the latest is sent. Never load-bearing, so failures are logged and dropped.
    """

    def __init__(self, client, channel: str, ts: str, min_interval: float = 1.2):
        self.client = client
        self.channel, self.ts = channel, ts
        self.min_interval = min_interval
        self._pending: str | None = None
        self._last = 0.0
        # Held here, so unlike other spawned work it needs no registry to
        # survive garbage collection.
        self._task: asyncio.Task | None = None

    async def update(self, crumb: str) -> None:
        """Show `crumb`, once the pacing allows. Pass `self.update` where a `ProgressFn` is wanted."""
        self._pending = crumb
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._flush())

    async def _flush(self) -> None:
        wait = self.min_interval - (time.monotonic() - self._last)
        if wait > 0:
            await asyncio.sleep(wait)
        crumb, self._pending = self._pending, None
        if crumb is None:
            return
        self._last = time.monotonic()
        try:
            update = render.progress(crumb)
            await self.client.chat_update(channel=self.channel, ts=self.ts, text=update.text, blocks=update.blocks)
        except Exception:
            log.debug("progress update dropped", exc_info=True)
