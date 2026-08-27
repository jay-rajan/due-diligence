# DueDiligence

A public-company due-diligence **workflow** over SEC filings, with the SEC data
exposed through an **MCP server**.

You give it a ticker and a YAML file of investment questions. It resolves the
company against SEC EDGAR, pulls the filings and XBRL facts, hands that evidence
to an LLM one question at a time, validates every citation, and writes a
Markdown report.

```bash
duediligence analyze MSFT --questions questions.yaml --years 5
```

## Why this is a workflow and not an agent

The pipeline in `workflow.py` is fixed, ordered and inspectable. The LLM is
called at exactly **one** step, to reason about evidence the workflow has
already gathered. It does not choose what to fetch, cannot loop on its own, and
cannot skip citation validation.

```
ticker -> resolve company -> filing metadata -> filings -> XBRL facts
       -> build evidence -> run questions (LLM) -> validate citations -> report
```

Due diligence is not open-ended. The same steps run for every company, and
determinism is the feature. `duediligence analyze MSFT --plan` prints the
pipeline and exits.

## Why MCP is here

SEC access is a *capability*, not a library call. It has its own auth rules
(User-Agent), rate limits, cache and failure modes, and it is useful to more
than this one application. That is exactly what MCP is for: putting a capability
behind a documented, discoverable, process-isolated boundary.

The lesson the project is built around is **capability boundary design**. SEC's
Company Facts response for Microsoft is:

```
4,881,196 bytes    562 us-gaap tags    ~1.2M tokens
```

It cannot go in a context window at any price. So the MCP server does not expose
it. It exposes `get_metric_history("MSFT", "revenue", 5)`, which returns five
numbers.

> An MCP tool's return value lands in someone's context window.
> Design the return, not just the call.

## Status

| Milestone | Contents | State |
|---|---|---|
| 1 | structure, CLI, config, YAML questions, models, tests | done |
| 2 | SEC client: CIK resolution, filings, cache, rate limiting | done |
| 3 | MCP server + client, with JSON-RPC frame tracing | next |
| 4 | XBRL company facts, normalised metrics | |
| 5 | LLM question answering with evidence | |
| 6 | Markdown report | |

## Setup

```bash
uv sync
cp .env.example .env     # then set SEC_USER_AGENT
```

SEC requires a descriptive User-Agent with a contact address on automated
requests and blocks generic ones, so `SEC_USER_AGENT` is mandatory and validated
at startup. **It is sent to SEC in the User-Agent header of every request.**

```
SEC_USER_AGENT=DueDiligence/0.1 (you@example.com)
```

`.env` is discovered from the current directory upward, then from
`~/.config/duediligence/.env`. Nearest file wins; an exported environment
variable beats every file. Since the User-Agent identifies *you* rather than a
project, the user-level file is usually where it belongs:

```bash
mkdir -p ~/.config/duediligence
echo 'SEC_USER_AGENT=DueDiligence/0.1 (you@example.com)' > ~/.config/duediligence/.env
```

The LLM is any OpenAI-compatible endpoint, configured by environment so no
business logic mentions a vendor:

```
DUEDILIGENCE_LLM_BASE_URL=https://openrouter.ai/api/v1
DUEDILIGENCE_LLM_API_KEY=sk-or-v1-...
DUEDILIGENCE_LLM_MODEL=qwen/qwen3-coder-30b-a3b-instruct
```

## Layout

```
duediligence/
├── src/duediligence/        the application: workflow, CLI, MCP client
└── mcp-servers/sec/         a SEPARATE package and process
    └── src/sec_mcp/         all SEC access lives here
```

The application does not import the SEC package. It gets SEC data by calling
MCP tools on a subprocess. That is what makes the MCP layer load-bearing rather
than decorative — and it is why the two packages each have their own
`pyproject.toml`, their own dependencies and their own tests.

The server ships a second entry point for humans:

```bash
sec-mcp-probe company MSFT
sec-mcp-probe filings MSFT --form 10-K --years 5
sec-mcp-probe fetch MSFT
sec-mcp-probe cache
```

It exists so you can tell which side of the boundary a bug is on.

## Questions

The workflow is driven entirely by YAML. Nothing is hardcoded.

```yaml
questions:
  - id: moat
    question: What durable competitive advantages does the company appear to have?
```

Swap the file, get a different due-diligence process.

## Output

Answers are structured, not prose: a conclusion, supporting evidence,
counter-evidence, and explicit unknowns. Every piece of evidence carries filing
type, date, accession number, section and SEC URL.

There are no invented scores like "Management Quality: 83/100". Confidence is
`high` / `medium` / `low`, because that is what reading filings can support.

## Tests

```bash
uv run pytest
```

No test touches the live SEC website; HTTP and LLM calls are mocked.

## Licence

MIT
