"""MCP client: connect, discover, invoke.

The five things a host does, in order, and all visible here rather than hidden
behind a helper:

    1. connect      spawn `sec-mcp` over stdio, or open an HTTP session
    2. initialize   the protocol handshake (the SDK sends it; --mcp-trace shows it)
    3. tools/list   DISCOVERY -- the client learns what exists at runtime,
                    including each tool's JSON Schema. Nothing about the SEC
                    server is compiled into this application.
    4. tools/call   invocation
    5. result       structured content back

Point 3 is the one that distinguishes MCP from calling a REST API. This module
contains no knowledge of `find_company` or `get_filing_toc`; it asks the server
what it can do. Swap in a different SEC server and the app keeps working.

Transport is a deployment detail, not an architectural one -- stdio for a local
subprocess, HTTP for a deployed instance. The tools are identical either way.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
from dataclasses import dataclass
from typing import Any, Protocol, Self, runtime_checkable

log = logging.getLogger(__name__)

DEFAULT_COMMAND = "sec-mcp"
DEFAULT_HTTP_PATH = "/mcp"


class McpError(Exception):
    """Any failure reaching or using the MCP server."""


@runtime_checkable
class McpCaller(Protocol):
    """What the workflow actually needs: one method.

    Depending on this rather than on SecMcpClient keeps the workflow testable
    without a subprocess, and states the real coupling -- the workflow does not
    care about transports, sessions or discovery, only that it can invoke a
    named tool and get structured data back.
    """

    def call(self, name: str, **arguments: Any) -> dict[str, Any]: ...

    # The caller owns the session lifetime -- one subprocess for a whole run,
    # not one per tool call. See SecMcpClient._open for why that matters.
    def __enter__(self) -> Any: ...

    def __exit__(self, *exc: object) -> None: ...


@dataclass(frozen=True)
class ToolSpec:
    """A tool as the SERVER described it, not as we assumed it to be."""

    name: str
    description: str
    input_schema: dict[str, Any]

    @property
    def required(self) -> list[str]:
        return list(self.input_schema.get("required", []))

    def summary(self) -> str:
        first = (self.description or "").strip().splitlines()[0] if self.description else ""
        return f"{self.name}({', '.join(self.required)}) -- {first}"


class SecMcpClient:
    """A thin, synchronous wrapper over one MCP session.

    Synchronous on purpose: the workflow is deterministic and sequential, and
    async here would buy nothing but colour. asyncio.run() is confined to this
    class so nothing above it has to care.
    """

    def __init__(self, endpoint: str | None = None, *, trace: bool = False):
        """endpoint: an http(s) URL for a deployed server, or None to spawn
        `sec-mcp` locally over stdio."""
        self.endpoint = endpoint
        self.trace = trace or bool(os.environ.get("MCP_TRACE"))
        self._tools: dict[str, ToolSpec] | None = None
        self._client: Any = None
        self._loop: Any = None
        self._thread: Any = None

    # ── transport ────────────────────────────────────────────────────
    def _transport(self):
        from fastmcp.client.transports import StdioTransport, StreamableHttpTransport

        if self.endpoint:
            url = self.endpoint.rstrip("/")
            if not url.endswith(DEFAULT_HTTP_PATH):
                url += DEFAULT_HTTP_PATH
            self._log_transport(f"HTTP {url}")
            return StreamableHttpTransport(url)

        command = shutil.which(DEFAULT_COMMAND)
        if not command:
            raise McpError(
                f"{DEFAULT_COMMAND!r} is not on PATH. The MCP server is a separate "
                f"package: install it with `uv sync --all-packages`, or point at a "
                f"running instance with --mcp-endpoint http://host:8080"
            )
        self._log_transport(f"stdio  spawn {command}")
        # StdioTransport, not PythonStdioTransport: `sec-mcp` is a console-script
        # launcher, not a .py file. Which is the point -- we run the server's
        # published COMMAND, exactly as any other MCP host would, rather than
        # reaching into its source tree.
        return StdioTransport(
            command=command,
            args=[],
            # The child's stderr is the host's terminal. Anything it logs shows
            # up in the user's session, so ask for quiet unless tracing.
            env={
                **os.environ,
                "FASTMCP_LOG_LEVEL": "DEBUG" if self.trace else "WARNING",
                "LOG_LEVEL": "DEBUG" if self.trace else "WARNING",
            },
        )

    def _log_transport(self, what: str) -> None:
        if self.trace:
            print(f"\x1b[2m[mcp] transport: {what}\x1b[0m")

    def _frame(self, direction: str, method: str, payload: Any) -> None:
        """Print the JSON-RPC traffic. FastMCP builds the frames, so this is a
        faithful summary rather than the literal bytes -- enough to watch the
        initialize / tools/list / tools/call lifecycle happen."""
        if not self.trace:
            return
        arrow = "->" if direction == "out" else "<-"
        body = json.dumps(payload, default=str)
        if len(body) > 220:
            body = body[:220] + f"... ({len(body)} chars)"
        print(f"\x1b[2m[mcp] {arrow} {method} {body}\x1b[0m")

    # ── session ──────────────────────────────────────────────────────
    # The client is synchronous but the SDK is async, so an event loop runs on
    # a background thread and coroutines are submitted to it. That keeps ONE
    # session -- one subprocess, one initialize handshake -- alive for the
    # client's lifetime.
    #
    # Without this, every tool call spawns a fresh server and re-runs Django
    # setup: measured at 0.4-0.8s each, which a twenty-call analysis pays
    # twenty times over.

    def __enter__(self) -> Self:
        self._open()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _open(self) -> None:
        if self._loop is not None:
            return
        import threading

        from fastmcp import Client

        self._loop = asyncio.new_event_loop()
        ready = threading.Event()

        def runner():
            asyncio.set_event_loop(self._loop)
            self._loop.call_soon(ready.set)
            self._loop.run_forever()

        self._thread = threading.Thread(target=runner, daemon=True, name="mcp-session")
        self._thread.start()
        ready.wait(timeout=10)

        self._client = Client(self._transport())
        self._submit(self._client.__aenter__())  # initialize handshake happens here

    def _submit(self, coro):
        assert self._loop is not None
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout=120)

    def close(self) -> None:
        if self._loop is None:
            return
        try:
            if self._client is not None:
                self._submit(self._client.__aexit__(None, None, None))
        except Exception as e:  # noqa: BLE001 -- teardown must not mask the
            # real error. If the session already died, closing it will fail in
            # ways we neither care about nor can act on.
            log.debug("error closing MCP session: %s", e)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._client = self._loop = self._thread = None

    def _run(self, fn):
        """Run fn(client) on the shared session, opening it on first use."""
        self._open()
        try:
            return self._submit(fn(self._client))
        except McpError:
            raise
        except Exception as e:  # transport, protocol, or server-side failure
            raise McpError(f"MCP session failed: {type(e).__name__}: {e}") from e

    # ── discovery ────────────────────────────────────────────────────
    def list_tools(self, *, refresh: bool = False) -> dict[str, ToolSpec]:
        """Ask the server what it can do. This is MCP's defining move: the
        capability set is learned at runtime, not compiled in."""
        if self._tools is not None and not refresh:
            return self._tools

        async def run(client):
            self._frame("out", "tools/list", {})
            tools = await client.list_tools()
            self._frame("in", "tools/list", {"tools": [t.name for t in tools]})
            return tools

        tools = self._run(run)
        self._tools = {
            t.name: ToolSpec(t.name, t.description or "", t.inputSchema or {}) for t in tools
        }
        return self._tools

    # ── invocation ───────────────────────────────────────────────────
    def call(self, name: str, **arguments: Any) -> dict[str, Any]:
        """Invoke a tool and return its structured result.

        Validates the tool exists and that required arguments are present
        BEFORE going over the wire -- the server's schema is right there, so a
        round trip to be told what we could have checked is waste.
        """
        tools = self.list_tools()
        spec = tools.get(name)
        if spec is None:
            raise McpError(f"no tool named {name!r}. Available: {sorted(tools)}")
        missing = [r for r in spec.required if r not in arguments]
        if missing:
            raise McpError(f"{name} requires {missing}")

        async def run(client):
            self._frame("out", f"tools/call {name}", arguments)
            result = await client.call_tool(name, arguments)
            self._frame("in", f"tools/call {name}", result.structured_content or {})
            return result

        result = self._run(run)

        if getattr(result, "is_error", False):
            text = ""
            for block in result.content or []:
                text += getattr(block, "text", "")
            # A tool error is a RESULT, not a transport failure -- MCP returns
            # HTTP 200 with isError so a model can read and recover from it.
            raise McpError(text or f"{name} failed with no message")

        data = result.structured_content
        if data is None:
            raise McpError(f"{name} returned no structured content")
        return data
