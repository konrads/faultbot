"""What the agent can reach: source to read, and observability to query.

One module per backend — `splunk`, `prometheus`, `deployments` — with `reachable` holding what asking any
of them has in common, and `server` assembling the tools into a single in-process MCP server. Staging the
source tree the agent reads is not a tool it can call, so that lives outside this package, in `git.py`.
"""

from __future__ import annotations

from . import deployments
from .server import CRUMB_ARGS, MCP_NAME, TOOL_NAMES, mcp_server, unavailable

__all__ = ["CRUMB_ARGS", "MCP_NAME", "TOOL_NAMES", "deployments", "mcp_server", "unavailable"]
