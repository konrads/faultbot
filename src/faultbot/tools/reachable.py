"""Whether a backend will answer, asked once before an investigation starts.

The rule is the same for every HTTP backend and is stated here rather than
repeated: any answer at all proves the host and TLS are good, so the only
response that means a query would really fail is a refused credential. A
backend that is merely unconfigured is unavailable too, and says which
variable is missing.
"""

from __future__ import annotations

from typing import Any

import aiohttp

# Short: this runs before the agent starts, and a slow check would just delay
# an investigation that can proceed without that backend anyway.
TIMEOUT = aiohttp.ClientTimeout(total=3)

REFUSED = (401, 403)


async def unavailable_reason(name: str, url: str, **request: Any) -> str:
    """ "" if `name` will answer, else why it will not."""
    try:
        async with (
            aiohttp.ClientSession(timeout=TIMEOUT) as session,
            session.get(url, **request) as res,
        ):
            return f"{name} rejected the request ({res.status})" if res.status in REFUSED else ""
    except Exception as e:  # noqa: BLE001 - any failure means unavailable
        return f"{type(e).__name__}: {e}"
