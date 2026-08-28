"""MCP client: connect, discover, invoke.

The four things a host does, in order, and all visible here rather than hidden
behind a helper:

    1. connect      open an HTTP session to a RUNNING server
    2. initialize   the protocol handshake (the SDK sends it; --mcp-trace shows it)
    3. tools/list   DISCOVERY -- the client learns what exists at runtime,
                    including each tool's JSON Schema. Nothing about the SEC
                    server is compiled into this application.
    4. tools/call   invocation, structured result back

Point 3 is what distinguishes MCP from calling a REST API. This module contains
no knowledge of `find_company` or `get_filing_toc`; it asks the server what it
can do. Point a different SEC server at it and the app keeps working.

THE SERVER IS ASSUMED TO BE RUNNING. This client does not spawn one. Managing
another program's lifecycle is a supervisor's job, not an application's, and
mixing the two produced a client that was two-thirds process plumbing:

    subprocess spawn per call   400-800 ms
    fresh HTTP connection/call       77 ms
    one persistent HTTP session        4 ms

Start it with `sec-mcp-http` and point at it with --mcp-endpoint (default
http://localhost:8080). The same decision is what makes the server deployable:
a stdio server has no socket and cannot live behind a load balancer.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass
from typing import Any, Protocol, Self, runtime_checkable

log = logging.getLogger(__name__)

DEFAULT_ENDPOINT = "http://localhost:8080"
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

    # The planner needs the catalogue, so discovery is part of the contract now
    # rather than an implementation detail of one client.
    def list_tools(self, *, refresh: bool = False) -> dict[str, ToolSpec]: ...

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
        """endpoint: base URL of a running server. Defaults to
        $DUEDILIGENCE_MCP_ENDPOINT, then http://localhost:8080."""
        self.endpoint = (
            endpoint or os.environ.get("DUEDILIGENCE_MCP_ENDPOINT") or DEFAULT_ENDPOINT
        )
        self.trace = trace or bool(os.environ.get("MCP_TRACE"))
        self._tools: dict[str, ToolSpec] | None = None
        self._client: Any = None
        self._runner: Any = None

    # ── transport ────────────────────────────────────────────────────
    def _transport(self):
        from fastmcp.client.transports import StreamableHttpTransport

        url = self.endpoint.rstrip("/")
        if not url.endswith(DEFAULT_HTTP_PATH):
            url += DEFAULT_HTTP_PATH
        if self.trace:
            print(f"\x1b[2m[mcp] connect {url}\x1b[0m")
        return StreamableHttpTransport(url)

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

    # ── session ────────────────────────────────────────────────────
    # The client is synchronous but the SDK is async. asyncio.Runner (3.11+)
    # keeps ONE event loop alive across run() calls, which is exactly what a
    # synchronous caller over a persistent async session needs -- no thread, no
    # run_coroutine_threadsafe.
    #
    # One session matters: without it every tool call spawns a fresh server and
    # re-runs Django setup, measured at 0.4-0.8s each, which a twenty-call
    # analysis pays twenty times over.

    def __enter__(self) -> Self:
        self._open()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _open(self) -> None:
        if self._runner is not None:
            return
        from fastmcp import Client

        self._runner = asyncio.Runner()
        self._client = Client(self._transport())
        try:
            self._runner.run(self._client.__aenter__())   # initialize handshake
        except Exception as e:  # noqa: BLE001 -- connection failure arrives as
            # anything from OSError to a library RuntimeError, and all of them
            # mean the same thing to a user: the server is not there. This is
            # the most likely failure now that the server is assumed running,
            # so it must read as a setup problem, not a stack trace.
            self._runner.close()
            self._client = self._runner = None
            raise McpError(self._connect_hint(e)) from None

    def _connect_hint(self, e: Exception) -> str:
        detail = str(e)
        if any(w in detail.lower() for w in ("connect", "refused", "timeout", "unreachable")):
            return (
                f"cannot reach the MCP server at {self.endpoint}.\n"
                f"  Start it:  uv run sec-mcp-http\n"
                f"  Or point elsewhere:  --mcp-endpoint http://host:port"
            )
        return f"MCP session failed: {type(e).__name__}: {detail}"

    def close(self) -> None:
        if self._runner is None:
            return
        try:
            if self._client is not None:
                self._runner.run(self._client.__aexit__(None, None, None))
        except Exception as e:  # noqa: BLE001 -- teardown must not mask the real
            # error. If the session already died, closing it fails in ways we
            # neither care about nor can act on.
            log.debug("error closing MCP session: %s", e)
        finally:
            self._runner.close()
            self._client = self._runner = None

    def _run(self, fn):
        """Run fn(client) on the shared session, opening it on first use."""
        self._open()
        try:
            return self._runner.run(fn(self._client))
        except McpError:
            raise
        except Exception as e:  # transport, protocol, or server-side failure
            raise McpError(self._connect_hint(e)) from e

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

        return self._payload(name, result)

    @staticmethod
    def _payload(name: str, result) -> dict[str, Any]:
        """Get a dict out of a tool result, whichever shape the server used.

        `structuredContent` is the newer, typed field and is OPTIONAL. Plenty
        of servers return only `content` text blocks -- found by pointing this
        client at a third-party SEC server, which it rejected outright. Being
        strict about an optional field is not rigour, it is a portability bug:
        the whole promise of MCP is that any client talks to any server.
        """
        data = getattr(result, "structured_content", None)
        if isinstance(data, dict):
            return data

        text = "".join(
            getattr(b, "text", "") for b in (getattr(result, "content", None) or [])
        ).strip()
        if not text:
            raise McpError(f"{name} returned an empty result")
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            # Genuinely unstructured. Hand it back under a known key rather
            # than failing -- the caller can still use the prose.
            return {"text": text}
        return parsed if isinstance(parsed, dict) else {"result": parsed}
