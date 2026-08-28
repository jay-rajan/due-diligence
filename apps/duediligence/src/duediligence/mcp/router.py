"""One catalogue over many MCP servers.

The app talks to several servers -- ours for SEC, third-party ones for insider
transactions or market data -- and the workflow should not care which is which.
The router merges their tool lists and routes calls by prefix.

Namespacing is mandatory, not stylistic: our server and stefanoamorelli's both
publish `get_company_facts`, and they return different shapes. Prefixing keeps
both available so the planner can choose, rather than one silently shadowing
the other.

A denylist exists because a third-party server has no reason to respect OUR
context economics. Measured on this task, with the same question and model:

    evidence 11,397 tokens  ->  11 citations, 10 verbatim
    evidence 75,837 tokens  ->   1 citation, and the conclusion quoted a
                                 strategy line that is NOT IN THE FILING --
                                 recited from pretraining rather than read

That is attention dilution, not a context-window limit: the model handled 76K
tokens without error, in the same 15 seconds, and simply stopped reading. So
tools that return bulk text are excluded in favour of narrower equivalents.
"""

from __future__ import annotations

import logging
from typing import Any, Self

from .client import McpCaller, McpError, SecMcpClient, ToolSpec

log = logging.getLogger(__name__)

SEPARATOR = "."

# Tools excluded from the catalogue, with the reason. Not a judgement on the
# servers -- these are fine tools that do not fit this workflow's budget.
DEFAULT_DENYLIST: dict[str, str] = {
    "edgar.get_filing_content": "returns ~12.5K tokens of bulk filing text; "
    "sec.get_filing_section returns one targeted section instead",
    "edgar.get_available_crypto_tickers": "not relevant to equity due diligence",
    "edgar.get_crypto_prices": "not relevant to equity due diligence",
}


class McpRouter:
    """Satisfies McpCaller, so the workflow needs no changes to use it."""

    def __init__(
        self,
        servers: dict[str, str],
        *,
        trace: bool = False,
        denylist: dict[str, str] | None = None,
    ):
        if not servers:
            raise McpError("no MCP servers configured")
        # Typed against the protocol, not SecMcpClient: the router needs
        # list_tools and call, and saying so is what lets a test drive it
        # without a server. Same lesson as Workflow, one layer down.
        self.clients: dict[str, McpCaller] = {
            name: SecMcpClient(endpoint, trace=trace) for name, endpoint in servers.items()
        }
        self.denylist = DEFAULT_DENYLIST if denylist is None else denylist
        self._tools: dict[str, ToolSpec] | None = None

    # ── lifecycle ────────────────────────────────────────────────────
    def __enter__(self) -> Self:
        for c in self.clients.values():
            c.__enter__()
        return self

    def __exit__(self, *exc: object) -> None:
        for c in self.clients.values():
            c.__exit__(None, None, None)

    # ── discovery ────────────────────────────────────────────────────
    def list_tools(self, *, refresh: bool = False) -> dict[str, ToolSpec]:
        """Merged, namespaced catalogue.

        A server that is down is skipped with a warning rather than failing the
        run: losing insider-transaction tools should degrade the analysis, not
        abort it.
        """
        if self._tools is not None and not refresh:
            return self._tools

        merged: dict[str, ToolSpec] = {}
        for server, client in self.clients.items():
            try:
                tools = client.list_tools(refresh=refresh)
            except McpError as e:
                log.warning("server %r unavailable, continuing without it: %s", server, e)
                continue
            for name, spec in tools.items():
                qualified = f"{server}{SEPARATOR}{name}"
                if qualified in self.denylist:
                    continue
                merged[qualified] = ToolSpec(
                    qualified, spec.description, spec.input_schema
                )
        if not merged:
            raise McpError(
                f"no tools available from any of {sorted(self.clients)}. "
                f"Are the servers running?"
            )
        self._tools = merged
        return merged

    def servers_available(self) -> list[str]:
        seen = {n.split(SEPARATOR, 1)[0] for n in self.list_tools()}
        return sorted(seen)

    # ── invocation ───────────────────────────────────────────────────
    def call(self, name: str, **arguments: Any) -> dict[str, Any]:
        """Route by prefix. An unqualified name is resolved if unambiguous, so
        existing pipeline steps that ask for `find_company` keep working."""
        qualified = name if SEPARATOR in name else self._qualify(name)
        if qualified in self.denylist:
            raise McpError(f"{qualified} is excluded: {self.denylist[qualified]}")
        tools = self.list_tools()
        if qualified not in tools:
            raise McpError(f"no tool named {qualified!r}. Available: {sorted(tools)[:12]}...")
        server, bare = qualified.split(SEPARATOR, 1)
        return self.clients[server].call(bare, **arguments)

    def _qualify(self, bare: str) -> str:
        matches = [n for n in self.list_tools() if n.split(SEPARATOR, 1)[1] == bare]
        if not matches:
            raise McpError(f"no tool named {bare!r} on any server")
        if len(matches) > 1:
            # Both servers publish get_company_facts. Guessing would silently
            # change which data a step reads.
            raise McpError(
                f"{bare!r} is ambiguous across servers: {matches}. Qualify it."
            )
        return matches[0]
