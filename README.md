# DueDiligence

A public-company due-diligence **workflow** over SEC filings, and the **MCP
server** that serves the filings.

```bash
duediligence analyze MSFT --questions questions.yaml --years 5
```

You give it a ticker and a YAML file of investment questions. It resolves the
company against SEC EDGAR, pulls the filings and XBRL facts *through MCP*, hands
scoped evidence to an LLM one question at a time, validates every citation, and
writes a Markdown report.

---

## Two things in one repository

```
apps/duediligence/     the workflow, the CLI, the MCP client   (the consumer)
servers/sec/           SEC EDGAR behind MCP + REST, in Django  (the capability)
```

They are **separate distributions** with their own dependencies, tests and
deployment. The application does not import the server — it spawns `sec-mcp` and
speaks JSON-RPC, or calls a deployed instance over HTTP.

That rule is not a convention here. `apps/duediligence/tests/test_boundary.py`
parses every file in the app and fails if an import of `sec_service`,
`mcp_face` or `config` appears:

```
AssertionError: workflow.py imports ['sec_service'] from servers/sec.
The application must reach SEC data over MCP, not by importing the server.
```

An enforced invariant beats a directory layout, because a layout only works
until someone writes the import that happens to resolve.

## Why this is a workflow and not an agent

The pipeline in `workflow.py` is fixed, ordered and inspectable
(`duediligence analyze MSFT --plan` prints it). The LLM is called **exactly
twice per question**, for two bounded decisions:

```
TOC (580–2,107 tok) ──► LLM: which sections? ──► ["anchor_a","anchor_b"]
                                                        │
   workflow: validate anchor ∈ TOC · enforce budget · fetch over MCP
             stamp provenance onto every excerpt
                                                        ▼
evidence (13–42K tok) ──► LLM: answer ──► {conclusion, evidence, counter, unknowns}
                                                        │
   workflow: validate_citations — every [En] cited must exist
```

The model never fetches, never loops, and cannot skip validation. An agent doing
this would be one conversation with an unbounded tool-calling loop; this is
**exactly 14 calls for 7 questions**, with predictable cost and verified
provenance.

## Why MCP is here

SEC access is a *capability*, not a library call: its own auth policy
(User-Agent), rate limits, cache and failure modes, useful to more than one
program. That is what MCP is for.

The lesson the project is built around is **capability boundary design**:

> An MCP tool's return value lands in someone's context window.
> Design the return, not just the call.

Measured on real filings:

| | tokens |
|---|---|
| SEC Company Facts for MSFT (4.88 MB, 562 tags) | ~1,200,000 |
| A whole 10-K — AAPL / MSFT / **JPM** | 51,681 / 92,824 / **294,303** |
| One section (Item 1A Risk Factors) | 17,011 – 28,137 |
| A filing's table of contents | **580 – 2,107** |
| `get_metric_history("MSFT","revenue",5)` | **299** |

`get_metric_history` is a **4,500x** reduction on the raw Company Facts payload,
and the numbers are typed and tagged rather than parsed out of HTML tables.

JPMorgan's 10-K exceeds a 262K context window **on its own**. So no tool returns
a filing, and none returns Company Facts. `get_filing_toc` costs a rounding
error and tells you what to fetch; `get_filing_section` fetches one thing.

## Quick start

```bash
uv sync --all-packages
cp .env.example .env          # then set SEC_USER_AGENT
```

SEC blocks automated requests without a descriptive User-Agent, so it is
mandatory and validated at startup:

```
SEC_USER_AGENT=DueDiligence/0.1 (you@example.com)
```

`.env` is found from the working directory upward, then
`~/.config/duediligence/.env`.

### Run the server

```bash
uv run sec-mcp-http                  # MCP at /mcp + REST at /api/, port 8080
uv run sec-mcp                       # MCP over stdio, for a host to spawn
uv run sec-mcp-probe filings MSFT    # plain CLI, for humans
```

`manage.py runserver` serves **only** `/api/` — MCP is an ASGI app mounted in
`config/asgi.py`, and Django's dev server is WSGI. That 404 is expected.

### Call it

```bash
curl "http://localhost:8080/api/filings/?ticker=MSFT&form=10-K&years=3"

curl -s -X POST http://localhost:8080/mcp \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' \
  | grep '^data: ' | sed 's/^data: //'
```

### Run the workflow

**The server must already be running.** The app does not spawn it — managing
another program's lifecycle is a supervisor's job, not an application's, and
assuming a running server is also what makes the server deployable.

```bash
uv run sec-mcp-http                              # terminal 1

uv run duediligence analyze MSFT --plan          # terminal 2: pipeline only
uv run duediligence analyze MSFT --years 3
uv run duediligence analyze MSFT --mcp-trace     # show the protocol traffic
uv run duediligence analyze MSFT --llm-trace     # show prompts, tokens, finish_reason
uv run duediligence analyze MSFT -o report.md    # writes reports/MSFT-<date>.md by default
uv run duediligence analyze AAPL --mcp-endpoint http://sec.internal:8080
```

Default endpoint is `http://localhost:8080`, overridable with
`--mcp-endpoint` or `$DUEDILIGENCE_MCP_ENDPOINT`. If nothing is listening:

```
error cannot reach the MCP server at http://localhost:8080.
  Start it:  uv run sec-mcp-http
  Or point elsewhere:  --mcp-endpoint http://host:port
```

`--mcp-trace` prints the lifecycle:

```
[mcp] transport: stdio  spawn .../.venv/bin/sec-mcp
[mcp] -> tools/list {}
[mcp] <- tools/list {"tools": ["find_company","list_filings","get_filing",
                               "get_filing_toc","get_filing_section"]}
[mcp] -> tools/call find_company {"ticker_or_name": "MSFT"}
[mcp] <- tools/call find_company {"cik": "0000789019", "name": "MICROSOFT CORP", ...}
```

The app compiles in no knowledge of those five tools — it asks at runtime.
Transport is a deployment detail: `--mcp-endpoint` swaps a spawned subprocess
for a deployed server, and nothing above the client changes.

## Multiple MCP servers

The app talks to several servers at once. Tools are namespaced by server, so
two servers publishing `get_company_facts` both stay available and the planner
can choose:

```bash
export DUEDILIGENCE_MCP_SERVERS="sec=http://localhost:8080,edgar=http://localhost:9870"

uv run sec-mcp-http                                       # ours
uv tool install sec-edgar-mcp                             # a third-party one
sec-edgar-mcp --transport streamable-http --port 9870
```

Third-party servers are installed as **isolated tools, never as dependencies**
— `uv add` would put their code on the app's import path, which is exactly
what `test_boundary.py` prevents.

Steps 1–4 read from one named server (`sec.*`): they run identically for every
company and must not depend on which other servers happen to be attached. Only
step 5 plans across the whole catalogue.

### What it buys

`alignment` — *"are management's actions aligned with their stated
priorities?"* — was answered from management describing themselves in MD&A.
With a Form 4 server attached, the planner reaches for
`edgar.analyze_insider_sentiment` and answers it from what executives did with
their own money.

### Saying no

Questions no attached server can answer are reported as such rather than
answered from the wrong source:

```
valuation  low  0 cited
  open: No available data source covers this: valuation multiples such as
        P/E ratio are not available in SEC filings or XBRL data
```

That also tells you which server to add next.

### The denylist

A third-party server has no reason to respect this workflow's context budget.
Measured, same question and model:

| evidence | citations | verbatim |
|---|---|---|
| 11,397 tokens (one section) | 11 | 10/11 |
| 75,837 tokens (whole filing) | **1** | 1/1 |

The wide answer also quoted a strategy line **not present in the filing** —
recited from pretraining rather than read. The model handled 76K tokens without
error in the same 15 seconds; it simply stopped reading. So bulk-text tools are
excluded in favour of narrower equivalents, and the budget check is enforced
regardless.

## MCP tools

| Tool | Returns |
|---|---|
| `find_company` | CIK and metadata for a ticker or name |
| `list_filings` | six fields per filing, not SEC's full payload |
| `get_filing` | metadata and size — **never the body** |
| `get_filing_toc` | anchors and labels, ~700–3,000 tokens |
| `get_filing_section` | one section, with a hard token cap |
| `get_company_facts` | a **catalogue** of available metrics — not the data |
| `get_metric_history` | one metric over time, ~300 tokens |

Every tool has a REST twin, and `servers/sec/tests/test_facade_parity.py` fails
if one façade gains a capability the other lacks.

## Status

| Milestone | | |
|---|---|---|
| 1 | structure, CLI, config, YAML questions, models | done |
| 2 | SEC client: CIK, filings, cache, rate limiting | done |
| 3 | MCP server, REST façade, deployability | done |
| 3 | MCP **client** in the app | done |
| 4 | XBRL company facts, normalised metrics | done |
| 5 | LLM question answering with verified evidence | done |
| 6 | Markdown report | done |

## Tests

```bash
uv run pytest              # both members
uv run ruff check .
uv run pyrefly check       # from servers/sec
```

No test touches the live SEC website; HTTP and LLM calls are mocked.

## Licence

MIT
