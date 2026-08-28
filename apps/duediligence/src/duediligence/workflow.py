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

import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

from .analysis import EvidenceItem, answer_question, choose_sections, metrics_evidence
from .config import Settings
from .llm import LLMClient, make_llm
from .mcp import McpCaller, McpError, SecMcpClient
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
        self.mcp: McpCaller = mcp or SecMcpClient(endpoint=request.mcp_endpoint, trace=request.mcp_trace)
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
        data = self.mcp.call("find_company", ticker_or_name=self.request.ticker)
        self.state.company = Company(
            cik=data["cik"],
            ticker=data.get("ticker") or self.request.ticker,
            name=data["name"],
            sic_description=data.get("sic_description"),
        )

    def _step_list_filings(self) -> None:
        assert self.state.company is not None
        data = self.mcp.call(
            "list_filings",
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
                "get_filing_toc",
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
        cat = self.mcp.call("get_company_facts", ticker=ticker, years=self.request.years)

        available = [m["metric"] for m in cat["metrics"] if m["available"]]
        unavailable = {
            m["metric"]: m["unavailable_reason"] for m in cat["metrics"] if not m["available"]
        }

        series_list: list[MetricSeries] = []
        for metric in available:
            data = self.mcp.call(
                "get_metric_history", ticker=ticker, metric=metric, years=self.request.years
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
        """Assemble numbered, provenance-stamped evidence for each question.

        Routing happens here: one cheap LLM call per question over the table of
        contents, then the chosen sections are fetched. The metrics go to every
        question because they are ~300 tokens and often relevant.
        """
        assert self.state.company is not None
        ticker = self.state.company.ticker
        base = metrics_evidence(self.state.financials)
        # Sections come from the most recent filing. Multi-year section
        # comparison (for "which risks increased") is a later concern; the
        # metrics already span every year.
        latest = self.state.filings[0] if self.state.filings else None
        toc = self.state.tocs.get(latest.accession_number, []) if latest else []

        for q in self.questions:
            items = list(base)
            n = len(items) + 1
            anchors = choose_sections(self.llm, q, toc) if (latest and toc) else []
            if latest is None:
                self.state.evidence[q.id] = items
                continue
            spent = 0
            for anchor in anchors:
                remaining = self.request.max_evidence_tokens - spent
                if remaining < 1000:
                    log.warning("evidence budget exhausted for %s", q.id)
                    break
                try:
                    sec = self.mcp.call(
                        "get_filing_section",
                        ticker=ticker,
                        accession_number=latest.accession_number,
                        anchor=anchor,
                        max_tokens=min(remaining, 12_000),
                    )
                except McpError as e:
                    log.warning("could not fetch %s for %s: %s", anchor, q.id, e)
                    continue
                spent += sec.get("estimated_tokens", 0)
                items.append(
                    EvidenceItem(
                        id=f"E{n}",
                        kind="filing_text",
                        text=sec["text"],
                        filing_type=latest.form,
                        filing_date=str(latest.filing_date),
                        accession_number=latest.accession_number,
                        section=sec.get("label"),
                        source_url=latest.url,
                    )
                )
                n += 1
            self.state.evidence[q.id] = items

    def _step_run_questions(self) -> None:
        """One LLM call per question. Questions are independent, so they run
        concurrently -- the pipeline stays sequential, only this fan-out is
        parallel."""
        from concurrent.futures import ThreadPoolExecutor

        def one(q: Question) -> QuestionResult:
            return answer_question(self.llm, q, self.state.evidence.get(q.id, []))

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
