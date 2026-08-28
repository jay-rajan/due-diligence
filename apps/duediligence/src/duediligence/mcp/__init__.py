"""The application's MCP client.

This is the ONLY way the app reaches SEC data. It does not import the server --
apps/duediligence/tests/test_boundary.py fails if it ever does. It starts the
server as a subprocess, or connects to a deployed one, and speaks JSON-RPC.
"""

from .client import McpCaller, McpError, SecMcpClient, ToolSpec

__all__ = ["McpCaller", "McpError", "SecMcpClient", "ToolSpec"]
