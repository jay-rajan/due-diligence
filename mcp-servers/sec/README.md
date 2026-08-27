# duediligence-sec-mcp

An MCP server exposing SEC EDGAR company, filing and XBRL data.

This is a **separate package from the application that uses it**, with its own
dependencies and its own process. That separation is the point: SEC access is a
capability, not a library call. It has its own auth policy (User-Agent), its own
rate limits, its own cache and its own failure modes — and it is useful to more
than one program.

## Two entry points

```bash
sec-mcp            # speaks MCP over stdio; this is what a host spawns
sec-mcp-probe      # a plain CLI over the same code, for humans
```

`sec-mcp-probe` exists so you can tell which side of the boundary a bug is on.
If `sec-mcp-probe filings MSFT` works and the MCP tool does not, the problem is
in the MCP layer, not in SEC access.

```bash
sec-mcp-probe company MSFT
sec-mcp-probe filings MSFT --form 10-K --years 5
sec-mcp-probe fetch MSFT
sec-mcp-probe cache
```

## Capability boundary

The design rule this server is built around:

> An MCP tool's return value lands in someone's context window.
> Design the return, not just the call.

SEC's Company Facts response for Microsoft is **4,881,196 bytes across 562
us-gaap tags** — roughly 1.2M tokens. It cannot be returned to a model at any
price. So this server does not expose it. It exposes narrow, composed views:
`get_metric_history("MSFT", "revenue", 5)` returns five numbers.

The raw payload stays on this side of the boundary, where it belongs.

## SEC policy

SEC requires a descriptive User-Agent with a contact address on automated
requests and blocks generic ones:

```
SEC_USER_AGENT=DueDiligence/0.1 (you@example.com)
```

The server owns this, not the caller — the caller does not make the requests and
could not set it meaningfully.

Requests are paced at 5/s against SEC's published 10/s ceiling, using a
minimum-interval gate rather than a token bucket: a bucket permits bursts, and a
burst is what gets an IP blocked.

## Caching

Responses are cached under `.cache/duediligence/`, with the TTL chosen by what
kind of thing it is:

| Resource | Policy | Why |
|---|---|---|
| Filing document | **never expires** | Accession numbers are never reused and the document never changes |
| Ticker → CIK map | 24h | New registrants appear |
| Submission history | 6h | Grows with each filing |
| Company facts | 6h | Updated on each filing |

Conflating those is how you end up either re-downloading filings you already
have, or serving a filing list that is three weeks stale.
