# sec — SEC EDGAR as an MCP server *and* a REST API

One Django service, one service layer, two façades:

```
POST /mcp            JSON-RPC 2.0  — discovered at runtime by a model
GET  /api/filings/   plain HTTP    — read from docs by a programmer
                        │
                        └── both call SecService → SEC EDGAR
```

## What is the difference between MCP and a normal HTTP server?

At the transport level, nothing — both are ASGI apps mounted on one router in
`config/asgi.py`. The difference is the **contract** above the transport:

| | REST | MCP |
|---|---|---|
| Surface | many URLs × verbs | one endpoint, JSON-RPC methods |
| Discovery | OpenAPI, read at build time | `tools/list`, **in-band at runtime** |
| Consumer | code a human wrote | a model choosing at runtime |
| Schema | documentation | part of the protocol |
| Errors | HTTP status codes | tool failures are *results* the model reads |

REST is designed for a programmer who reads docs. MCP is designed for a model
that reads schemas at runtime.

## Façade parity

Both façades expose the same capabilities, and a test enforces it:

| Capability | REST | MCP |
|---|---|---|
| `find_company` | `GET /api/company/?ticker=` | `find_company` |
| `list_filings` | `GET /api/filings/?ticker=&form=&years=` | `list_filings` |
| `get_filing` | `GET /api/filing/?ticker=&accession=` | `get_filing` |
| `health` | `GET /api/health/` | — *(REST-only: liveness is for a load balancer, not a model)* |

`SecService` keeps the two from sharing logic that could drift, but it cannot
stop a façade *forgetting* to expose something — which is exactly what happened
once, with `get_filing`. `tests/test_facade_parity.py` derives the capability
set from `SecService` and fails if either façade is missing one, unless it is
listed as a single-façade exception **with a written reason**.

Each REST route is `name=`d after its capability rather than given a URL-ish
label, which is what makes the check mechanical.

The payloads are byte-identical; only the envelopes differ:

| | REST | MCP |
|---|---|---|
| Framing | plain JSON body | SSE — `event: message` / `data: {...}` |
| Payload at | root of the body | `result.structuredContent` |
| Also as | — | a JSON *string* in `result.content[0].text` |
| Error status | HTTP 404 | **HTTP 200**, `isError: true` |

That last row is the important one. REST returns a status code for *your code*
to branch on. MCP returns 200 with an error payload because the failure is for
*a model* to read and recover from — a transport-level error would never reach
it.

## Capability boundary

SEC's Company Facts response for Microsoft is **4,881,196 bytes across 562
us-gaap tags** — roughly 1.2M tokens. It cannot be returned to a model at any
price, so no tool returns it. `get_filing` deliberately withholds the document
body (a 10-K is ~8.5MB of HTML) and returns metadata plus a size.

> An MCP tool's return value lands in someone's context window.
> Design the return, not just the call.

## Running it

```bash
sec-mcp-http                             # MCP + REST over HTTP :8080
sec-mcp                                  # MCP over stdio (a host spawns this)
sec-mcp-probe filings MSFT               # plain CLI, for humans
python manage.py check                   # Django management commands
```

### `manage.py runserver` does not serve MCP

| | serves | why |
|---|---|---|
| `manage.py runserver` | `/api/` only | Django's dev server is **WSGI** |
| `sec-mcp-http` | `/api/` **and** `/mcp` | uvicorn running `config.asgi` |

```
manage.py runserver 8077   ->  GET /api/health/  200
                               POST /mcp         404
```

That 404 is not a bug. MCP is an ASGI application mounted in `config/asgi.py`,
and WSGI cannot host it. It is the most concrete demonstration in this repo of
what "MCP is just another ASGI app" actually means: `runserver` is for
`check`/`shell`/settings work, `sec-mcp-http` is for running the service.

`sec-mcp-probe` exists so you can tell which side of a boundary a bug is on. If
the probe works and the MCP tool does not, the problem is in the protocol layer.

## Why Django

Not for the ORM — there is no database, and `INSTALLED_APPS` is one entry.
Django is here for three things:

1. **A pluggable cache backend.** Locally a file cache; set `REDIS_URL` and it
   becomes shared across instances. The previous hand-rolled disk cache could
   not make that jump.
2. **An ASGI application** to mount MCP alongside, so one process serves both.
3. Settings, logging and deployment conventions we do not have to invent.

## Scaling

`stateless_http=True` means no session is established, so any request can land
on any instance — the requirement for autoscaling. (The 2026-07-28 MCP spec
removes transport sessions entirely; this SDK still implements 2025-11-25.)

Two things do **not** autoscale by themselves, and both are about the capability
rather than the protocol:

| Problem | Why | Fix |
|---|---|---|
| Rate limiting | The limiter is per-process. 10 instances × 5 req/s = 50 req/s, over SEC's 10/s ceiling → IP block | Shared token bucket in Redis, or `ceiling ÷ max_instances` |
| Caching | Cloud Run disks are per-instance and ephemeral → N cold caches, N× SEC traffic | `REDIS_URL` |

The protocol made itself stateless. The half specific to what the server
*wraps* — upstream quotas, caches, credentials — is still yours.

## Configuration

```
SEC_USER_AGENT=DueDiligence/0.1 (you@example.com)   # required; SEC blocks generic agents
REDIS_URL=redis://...                                # optional; enables shared cache
DUEDILIGENCE_SEC_RPS=5                               # requests/sec, SEC ceiling is 10
PORT=8080                                            # injected by Cloud Run
```
