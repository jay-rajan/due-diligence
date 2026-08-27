"""The pipeline is the contract: fixed, ordered, and not chosen by a model."""

import pytest

from duediligence.config import Settings
from duediligence.models import Question
from duediligence.workflow import PIPELINE, AnalysisRequest, StepPending, Workflow

SETTINGS = Settings(sec_user_agent="DueDiligence/0.1 (test@example.com)")
QUESTIONS = [Question(id="business", question="What does it do?")]


def make() -> Workflow:
    return Workflow(AnalysisRequest(ticker="MSFT"), SETTINGS, QUESTIONS)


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


def test_run_stops_at_first_unimplemented_step():
    with pytest.raises(StepPending, match="resolve_company"):
        make().run()
