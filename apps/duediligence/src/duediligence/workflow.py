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
from datetime import UTC, datetime
from pathlib import Path

from .config import Settings
from .models import AnalysisReport, Company, Filing, FinancialSnapshot, Question, QuestionResult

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


@dataclass
class WorkflowState:
    """Accumulates as the pipeline runs. Explicit rather than hidden in self so
    it is obvious what each step contributes."""

    company: Company | None = None
    filings: list[Filing] = field(default_factory=list)
    financials: FinancialSnapshot | None = None
    evidence_context: str | None = None
    results: list[QuestionResult] = field(default_factory=list)


class StepPending(NotImplementedError):
    """Raised by the runner when a step has no implementation yet."""


class Workflow:
    def __init__(self, request: AnalysisRequest, settings: Settings, questions: list[Question]):
        self.request = request
        self.settings = settings
        self.questions = questions
        self.state = WorkflowState()

    # ── introspection ────────────────────────────────────────────────
    def implemented(self, step: Step) -> bool:
        return hasattr(self, f"_step_{step.key}")

    def plan(self) -> list[tuple[Step, bool]]:
        return [(s, self.implemented(s)) for s in PIPELINE]

    # ── execution ────────────────────────────────────────────────────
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
        assert self.state.company is not None
        return AnalysisReport(
            company=self.state.company,
            years=self.request.years,
            generated_at=datetime.now(tz=UTC).date(),  # explicit tz: report dates must not drift
            results=self.state.results,
            financials=self.state.financials,
            filings_examined=self.state.filings,
        )
