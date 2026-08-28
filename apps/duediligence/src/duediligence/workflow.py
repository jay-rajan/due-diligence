"""The workflow. This module owns execution.

THE ARCHITECTURAL POINT OF THE PROJECT: this is a workflow, not an agent. The
pipeline below is fixed, ordered and inspectable. An LLM is called at exactly
one step -- `run_questions` -- to reason about evidence the workflow has already
gathered. It never decides what to fetch next, never loops on its own, and
cannot skip validation.

Compare with an autonomous agent, where the model holds the loop and the
application only reacts. That is the right design when the task is open-ended.
Due diligence is not open-ended: the same nine steps run for every ticker, and
determinism is the feature.

PIPELINE is the single source of truth for what the app does. Each step is
implemented by a `_step_<key>` method; a step with no method yet reports as
pending. Milestones add methods, never new control flow.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

from .analysis import EvidenceItem, answer_question, metrics_evidence, plan_evidence
from .config import Settings
from .llm import LLMClient, make_llm
from .mcp import McpCaller, McpError, McpRouter
from .models import (
    AnalysisReport,
    Company,
    Filing,
    FinancialSnapshot,
    MetricPoint,
    MetricSeries,
    Question,
    QuestionResult,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Step:
    key: str
    name: str
    detail: str
    milestone: int


# The deterministic spine reads from ONE named server. Steps 1-4 run the same
# way for every company and every question, so they must not depend on which
# other servers happen to be attached -- and `get_company_facts` exists on more
# than one. Only step 5 plans across the whole catalogue.
SPINE = "sec"


PIPELINE: tuple[Step, ...] = (
    Step("resolve_company", "Resolve company", "ticker -> CIK via SEC company_tickers.json", 2),
    Step(
        "list_filings", "Retrieve filing metadata", "10-K/10-Q history for the requested period", 2
    ),
    Step("fetch_filings", "Retrieve filings", "download + cache primary documents", 2),
    Step(
        "company_facts", "Retrieve structured facts", "XBRL company facts -> normalised metrics", 4
    ),
    Step(
        "build_evidence",
        "Build evidence context",
        "sections + facts, sized for a context window",
        5,
    ),
    Step("run_questions", "Run each question", "one LLM call per question -> structured result", 5),
    Step(
        "validate_citations",
        "Validate source references",
        "every citation must resolve to a real filing",
        5,
    ),
    Step("render_report", "Generate report", "Markdown with evidence and sources", 6),
)


@dataclass
class AnalysisRequest:
    ticker: str
    years: int = 5
    questions_path: Path | None = None
    output_path: Path | None = None
    model: str | None = None
    refresh_cache: bool = False
    mcp_endpoint: str | None = None
    """Base URL of a RUNNING MCP server. The app never spawns one."""
    mcp_trace: bool = False
    llm_trace: bool = False
    max_evidence_tokens: int = 30_000
    """Hard ceiling on evidence per question. With user-written questions you
    cannot predict how much a router will want, so the budget is enforced
    rather than assumed."""


@dataclass
class WorkflowState:
    """Accumulates as the pipeline runs. Explicit rather than hidden in self so
    it is obvious what each step contributes."""

    company: Company | None = None
    filings: list[Filing] = field(default_factory=list)
    financials: FinancialSnapshot | None = None
    tocs: dict[str, list[dict]] = field(default_factory=dict)
    """accession number -> [{anchor, label}]. Cheap; the sections are not."""
    report_path: Path | None = None
    evidence: dict[str, list] = field(default_factory=dict)
    insufficient: dict[str, str] = field(default_factory=dict)
    """question id -> why no available tool can answer it."""
    """question id -> numbered evidence items."""
    results: list[QuestionResult] = field(default_factory=list)


class StepPending(NotImplementedError):
    """Raised by the runner when a step has no implementation yet."""


class Workflow:
    def __init__(
        self,
        request: AnalysisRequest,
        settings: Settings,
        questions: list[Question],
        mcp: McpCaller | None = None,
        llm: LLMClient | None = None,
    ):
        self.request = request
        self.settings = settings
        self.questions = questions
        self.state = WorkflowState()
        # Typed as McpCaller, not SecMcpClient: the workflow needs one method,
        # and saying so is what lets a test drive it without a subprocess.
        servers = (
            {"sec": request.mcp_endpoint}
            if request.mcp_endpoint
            else dict(settings.mcp_servers)
        )
        self.mcp: McpCaller = mcp or McpRouter(servers, trace=request.mcp_trace)
        # Lazy: the LLM is only needed from step 5 onward, and a --plan run
        # must not require an API key.
        self._llm: LLMClient | None = llm

    # ── introspection ────────────────────────────────────────────────
    def implemented(self, step: Step) -> bool:
        return hasattr(self, f"_step_{step.key}")

    def plan(self) -> list[tuple[Step, bool]]:
        return [(s, self.implemented(s)) for s in PIPELINE]

    # ── execution ────────────────────────────────────────────────────
    # ── steps ────────────────────────────────────────────────────────
    # Each step is small and does one thing. None of them knows how SEC data is
    # fetched -- that is the MCP client's problem, and the client does not know
    # what a workflow is. The seam is `self.mcp.call(name, **kwargs)`.

    def _step_resolve_company(self) -> None:
        data = self.mcp.call(f"{SPINE}.find_company", ticker_or_name=self.request.ticker)
        self.state.company = Company(
            cik=data["cik"],
            ticker=data.get("ticker") or self.request.ticker,
            name=data["name"],
            sic_description=data.get("sic_description"),
        )

    def _step_list_filings(self) -> None:
        assert self.state.company is not None
        data = self.mcp.call(
            f"{SPINE}.list_filings",
            ticker=self.state.company.ticker,
            form="10-K",
            years=self.request.years,
        )
        self.state.filings = [
            Filing(
                accession_number=f["accession_number"],
                form=f["form"],
                filing_date=date.fromisoformat(f["filing_date"]),
                report_date=date.fromisoformat(f["report_date"]) if f.get("report_date") else None,
                primary_document=f.get("primary_document"),
                url=f.get("url"),
            )
            for f in data["filings"]
        ]
        if not self.state.filings:
            raise McpError(
                f"no 10-K filings for {self.request.ticker} in the last {self.request.years} years"
            )

    def _step_fetch_filings(self) -> None:
        """Fetch each filing's table of contents, not the filing.

        The TOC is 580-2,107 tokens; the filings are 52,000-294,303. Reading the
        cheap thing first, then one section, is the entire capability-boundary
        argument made operational.
        """
        assert self.state.company is not None
        for filing in self.state.filings:
            toc = self.mcp.call(
                f"{SPINE}.get_filing_toc",
                ticker=self.state.company.ticker,
                accession_number=filing.accession_number,
            )
            self.state.tocs[filing.accession_number] = toc["sections"]

    def _step_company_facts(self) -> None:
        """Normalised financial metrics, via XBRL rather than filing text.

        This is the capability boundary paying for itself. SEC's raw Company
        Facts payload is ~1.3M tokens; asking for nine metrics costs ~300, and
        the numbers are typed and tagged rather than parsed out of HTML tables.
        Item 8 Financial Statements says the same thing in ~34,000 tokens of
        prose, which is why no question should ever route there.
        """
        assert self.state.company is not None
        ticker = self.state.company.ticker
        cat = self.mcp.call(f"{SPINE}.get_company_facts", ticker=ticker, years=self.request.years)

        available = [m["metric"] for m in cat["metrics"] if m["available"]]
        unavailable = {
            m["metric"]: m["unavailable_reason"] for m in cat["metrics"] if not m["available"]
        }

        series_list: list[MetricSeries] = []
        for metric in available:
            data = self.mcp.call(
                f"{SPINE}.get_metric_history",
                ticker=ticker,
                metric=metric,
                years=self.request.years,
            )
            series_list.append(
                MetricSeries(
                    metric=metric,
                    points=[
                        MetricPoint(
                            fiscal_year=p["fiscal_year"],
                            fiscal_period="FY",
                            value=p["value"],
                            unit=p["unit"],
                            tag=p["tag"],
                            accession_number=p.get("accession_number"),
                        )
                        for p in data["points"]
                    ],
                )
            )
        # A metric we could not resolve is recorded, not dropped. The report
        # should say "unavailable" rather than quietly omitting a row.
        series_list += [
            MetricSeries(metric=m, unavailable_reason=r) for m, r in unavailable.items()
        ]

        years = sorted({p.fiscal_year for s in series_list for p in s.points})
        self.state.financials = FinancialSnapshot(fiscal_years=years, series=series_list)

    @property
    def llm(self) -> LLMClient:
        if self._llm is None:
            self._llm = make_llm(
                self.settings, self.request.model, trace=self.request.llm_trace
            )
        return self._llm

    def _step_build_evidence(self) -> None:
        """Plan and gather evidence for each question.

        The workflow gathers the CHEAP catalogues first -- always, for every
        question -- then makes one planning call that can see all of them:

            tools/list from every server   ~1,200-3,800 tokens
            get_filing_toc                    580-2,107
            metric names from company_facts     ~300

        Doing that up front is what keeps this a single planning call rather
        than a loop: `get_filing_section` needs an anchor it cannot know before
        seeing the table of contents.
        """
        assert self.state.company is not None
        ticker = self.state.company.ticker
        latest = self.state.filings[0] if self.state.filings else None
        toc = self.state.tocs.get(latest.accession_number, []) if latest else []
        base = metrics_evidence(self.state.financials)
        catalogue = self.mcp.list_tools() if hasattr(self.mcp, "list_tools") else {}

        context = self._planning_context(ticker, latest, toc)

        for q in self.questions:
            items = list(base)
            calls, insufficient = plan_evidence(self.llm, q, catalogue, context)
            if insufficient:
                # A first-class outcome: no available tool can answer this.
                # More useful than an answer manufactured from the wrong source.
                self.state.insufficient[q.id] = insufficient
            spent = 0
            for call in calls:
                remaining = self.request.max_evidence_tokens - spent
                if remaining < 1000:
                    log.warning("evidence budget exhausted for %s", q.id)
                    break
                item = self._fetch_evidence(call, f"E{len(items) + 1}", latest, remaining)
                if item is None:
                    continue
                spent += len(item.text) // 4
                items.append(item)
            self.state.evidence[q.id] = items

    def _planning_context(self, ticker: str, latest, toc: list[dict]) -> str:
        """What the planner needs to write valid arguments."""
        lines = [f'ticker: "{ticker}"']
        if latest:
            lines.append(f'latest 10-K accession_number: "{latest.accession_number}"')
        if toc:
            names = ", ".join(f'{s["label"]} -> anchor "{s["anchor"]}"' for s in toc[:24])
            lines.append(f"sections of that filing: {names}")
        if self.state.financials:
            avail = [s.metric for s in self.state.financials.series if s.available]
            lines.append(f"financial metrics already gathered: {', '.join(avail)}")
        return "\n".join(lines)

    def _fetch_evidence(self, call: dict, eid: str, latest, budget: int) -> EvidenceItem | None:
        """Execute one planned call and wrap the result as evidence."""
        args = dict(call["args"])
        if "max_tokens" in (self.mcp.list_tools()[call["tool"]].input_schema.get(
            "properties"
        ) or {}):
            args["max_tokens"] = min(budget, 12_000)
        try:
            result = self.mcp.call(call["tool"], **args)
        except McpError as e:
            log.warning("evidence call %s failed: %s", call["tool"], e)
            return None

        text = result.get("text") or json.dumps(result, indent=None)[:budget * 4]
        return EvidenceItem(
            id=eid,
            kind="filing_text" if result.get("text") else "tool_result",
            text=text,
            filing_type=latest.form if latest else None,
            filing_date=str(latest.filing_date) if latest else None,
            accession_number=result.get("accession_number")
            or (latest.accession_number if latest else None),
            section=result.get("label") or call["tool"],
            source_url=latest.url if latest else None,
        )

    def _step_run_questions(self) -> None:
        """One LLM call per question. Questions are independent, so they run
        concurrently -- the pipeline stays sequential, only this fan-out is
        parallel."""
        from concurrent.futures import ThreadPoolExecutor

        def one(q: Question) -> QuestionResult:
            r = answer_question(self.llm, q, self.state.evidence.get(q.id, []))
            why = self.state.insufficient.get(q.id)
            if why:
                # The planner concluded no available tool covers this. Say it
                # in the report rather than leaving a thin answer unexplained.
                r.unanswered.append(f"No available data source covers this: {why}")
            return r

        with ThreadPoolExecutor(max_workers=4) as pool:
            self.state.results = list(pool.map(one, self.questions))

    def _step_validate_citations(self) -> None:
        """Deterministic. Every citation must resolve to a filing we actually
        retrieved, or an XBRL fact we actually fetched.

        answer_question already drops ids that were never in the evidence. This
        is the second gate: a citation naming an accession number outside the
        set we examined is dropped too.
        """
        known = {f.accession_number for f in self.state.filings}
        for r in self.state.results:
            for bucket in (r.evidence, r.counter_evidence):
                bad = [
                    e for e in bucket
                    if e.accession_number and e.accession_number not in known
                ]
                for e in bad:
                    log.warning("dropping citation to unknown filing %s", e.accession_number)
                    bucket.remove(e)

    def _step_render_report(self) -> None:
        """Deterministic. No LLM -- see reporting/markdown.py for why."""
        from pathlib import Path

        from .reporting.markdown import default_path, render_markdown

        report = self._build_report()
        text = render_markdown(report)
        out = self.request.output_path or Path(
            default_path(self.request.ticker, report.generated_at)
        )
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text)
        self.state.report_path = out
        log.info("wrote %s (%d bytes)", out, len(text))

    def _build_report(self) -> AnalysisReport:
        assert self.state.company is not None
        return AnalysisReport(
            company=self.state.company,
            years=self.request.years,
            generated_at=datetime.now(tz=UTC).date(),
            results=self.state.results,
            financials=self.state.financials,
            filings_examined=self.state.filings,
        )

    def run(self) -> AnalysisReport:
        for step in PIPELINE:
            handler = getattr(self, f"_step_{step.key}", None)
            if handler is None:
                raise StepPending(
                    f"step {step.key!r} ({step.name}) is not implemented yet "
                    f"-- arrives in milestone {step.milestone}"
                )
            log.info("step: %s", step.name)
            handler()
        return self._build_report()
