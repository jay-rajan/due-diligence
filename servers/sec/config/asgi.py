"""One ASGI application serving BOTH a REST API and MCP.

    POST /mcp            JSON-RPC 2.0   -- discovered at runtime by a model
    GET  /api/filings/   plain HTTP     -- read from docs by a programmer

Same process, same deployment, same credentials, same service layer. This is
the concrete answer to "what is the difference between an MCP server and a
normal HTTP server": at the transport level, nothing. Both are ASGI apps
mounted on one router. The difference is the contract above the transport --
one endpoint with in-band discovery versus many endpoints documented out of
band.

stateless_http=True is what makes this deployable behind an autoscaler: no
session is established, so any request can land on any instance.
"""

from __future__ import annotations

import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

from django.core.asgi import get_asgi_application

django_app = get_asgi_application()

from mcp_face.server import mcp

mcp_app = mcp.http_app(path="/", stateless_http=True)


async def application(scope, receive, send):
    """Route by path prefix. Deliberately hand-written rather than pulled from
    a mounting library, so it is obvious that MCP is just another ASGI app."""
    if scope["type"] == "lifespan":
        # FastMCP's session manager starts and stops here. Django's ASGI app
        # also wants lifespan; forward to MCP and let Django's no-op.
        return await mcp_app(scope, receive, send)
    if scope["type"] == "http" and scope.get("path", "").startswith("/mcp"):
        scope = dict(scope, path=scope["path"][len("/mcp") :] or "/")
        return await mcp_app(scope, receive, send)
    return await django_app(scope, receive, send)
