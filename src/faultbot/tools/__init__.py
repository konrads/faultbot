"""What the agent can reach: source to read, and observability to query.

One module per backend, assembled into a single in-process MCP server by `server.py`. Staging the source
tree the agent reads is not a tool it can call, so that lives outside this package, in `git.py`.
"""

from __future__ import annotations

from . import deployments
from .server import MCP_NAME, TOOL_NAMES, mcp_server

__all__ = ["MCP_NAME", "TOOL_NAMES", "deployments", "mcp_server"]
