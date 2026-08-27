"""Process entry points.

The same server, reachable three ways:

    sec-mcp                        MCP over stdio  -- a local host spawns it
    uvicorn config.asgi:application MCP over HTTP + REST -- deployable
    sec-mcp-probe                  a plain CLI     -- for humans debugging

stdio and HTTP are the same tools over different transports. That is the whole
of what "transport" means in MCP, and it is why the stdio version cannot be
deployed to Cloud Run: there is no socket, only a subprocess's pipes.
"""

from __future__ import annotations

import os


def _setup_django() -> None:
    import django

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    django.setup()


def mcp_stdio() -> None:
    """Run the MCP server over stdio.

    show_banner=False matters here and only here: on stdio the transport IS
    the process's standard streams, and a decorative banner on stderr lands in
    the host's terminal on every spawn. Over HTTP it is harmless.
    """
    import logging

    _setup_django()
    # On stdio, stderr belongs to the host's terminal. Anything we log there
    # appears in the user's session on every spawn, so stay quiet unless asked.
    logging.getLogger("FastMCP").setLevel(
        os.environ.get("LOG_LEVEL", "WARNING").upper()
    )
    from mcp_face.server import mcp

    mcp.run(transport="stdio", show_banner=False)


def mcp_http() -> None:
    """Run MCP + REST over HTTP, in the shape Cloud Run expects."""
    _setup_django()
    import uvicorn

    uvicorn.run(
        "config.asgi:application",
        host="0.0.0.0",
        port=int(os.environ.get("PORT") or 8080),  # Cloud Run injects PORT
        log_level=os.environ.get("LOG_LEVEL", "info").lower(),
    )
