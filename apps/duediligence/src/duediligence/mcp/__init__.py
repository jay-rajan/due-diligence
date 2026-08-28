"""The application's MCP client.

The ONLY way the app reaches SEC data. It does not import any server --
apps/duediligence/tests/test_boundary.py fails if it ever does.
"""

from .client import McpCaller, McpError, SecMcpClient, ToolSpec
from .router import McpRouter

__all__ = ["McpCaller", "McpError", "McpRouter", "SecMcpClient", "ToolSpec"]
