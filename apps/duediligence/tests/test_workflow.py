"""The pipeline is the contract: fixed, ordered, and not chosen by a model."""

from typing import Self

from duediligence.config import Settings
from duediligence.models import Question
from duediligence.workflow import PIPELINE, AnalysisRequest, Workflow

SETTINGS = Settings(sec_user_agent="DueDiligence/0.1 (test@example.com)")
QUESTIONS = [Question(id="business", question="What does it do?")]


class _NoMcp:
    """Keeps Workflow construction from spawning a real server in tests that
    only inspect the pipeline. Satisfies McpCaller, so the type checker accepts
    it where the real client goes -- which is the point of the protocol."""

    def call(self, name: str, **kw: object) -> dict:
        raise AssertionError(f"unexpected MCP call: {name}")

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def make() -> Workflow:
    return Workflow(AnalysisRequest(ticker="MSFT"), SETTINGS, QUESTIONS, mcp=_NoMcp())


def test_pipeline_is_ordered_and_unique():
    keys = [s.key for s in PIPELINE]
    assert len(keys) == len(set(keys))
    assert keys[0] == "resolve_company"
    assert keys[-1] == "render_report"


def test_llm_is_used_at_exactly_one_step():
    """The architectural claim, asserted. If a future milestone adds a second
    model-driven step, this test should fail and force a conversation."""
    assert [s.key for s in PIPELINE if "question" in s.detail] == ["run_questions"]


def test_plan_reports_every_step():
    plan = make().plan()
    assert len(plan) == len(PIPELINE)
    assert all(isinstance(ready, bool) for _, ready in plan)


def test_run_stops_at_the_first_unimplemented_step():
    """Milestones 1-3 implemented the first three steps, so the run now reaches
    company_facts before stopping. This test tracks that boundary deliberately:
    when milestone 4 lands it should fail and be moved on."""
    wf = make()
    pending = [s for s in PIPELINE if not wf.implemented(s)]
    assert pending[0].key == "render_report"
    assert pending[0].milestone == 6


def test_implemented_steps_are_the_ones_milestones_1_to_3_delivered():
    wf = make()
    done = [s.key for s in PIPELINE if wf.implemented(s)]
    assert done == [
        "resolve_company", "list_filings", "fetch_filings", "company_facts",
        "build_evidence", "run_questions", "validate_citations",
    ]
