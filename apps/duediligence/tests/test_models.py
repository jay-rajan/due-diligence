"""Models. The point of using pydantic here is that QuestionResult arrives from
an LLM, so 'malformed structured response' is an expected input, not a bug."""

import pytest
from pydantic import ValidationError

from duediligence.models import Evidence, MetricSeries, QuestionResult


def test_question_result_minimal():
    r = QuestionResult(id="moat", question="Q?", conclusion="Yes.")
    assert r.confidence == "low"  # honest default
    assert r.evidence == [] and r.counter_evidence == []


def test_question_result_rejects_invented_confidence():
    """No '83/100'. Confidence is a three-level scale or it is invalid."""
    with pytest.raises(ValidationError):
        # pyrefly: ignore[bad-argument-type]  -- invalid on purpose; that is
        # the assertion. The type checker agreeing is the point.
        QuestionResult(id="a", question="Q?", conclusion="C", confidence="83/100")  # type: ignore[arg-type]


def test_question_result_from_llm_json():
    payload = {
        "id": "management",
        "question": "Priorities?",
        "conclusion": "Cloud and AI capex.",
        "confidence": "medium",
        "evidence": [
            {
                "source_type": "filing_text",
                "excerpt": "We expect...",
                "filing_type": "10-K",
                "accession_number": "0000789019-25-000001",
                "section": "MD&A",
            }
        ],
        "unanswered": ["No segment-level capex disclosure."],
    }
    r = QuestionResult.model_validate(payload)
    assert r.evidence[0].section == "MD&A"
    assert r.unanswered == ["No segment-level capex disclosure."]


def test_malformed_llm_response_raises_validation_error():
    with pytest.raises(ValidationError):
        QuestionResult.model_validate({"id": "a", "conclusion": "missing question"})


def test_evidence_requires_excerpt():
    with pytest.raises(ValidationError):
        # pyrefly: ignore[missing-argument]  -- omitted on purpose.
        Evidence(source_type="filing_text")  # type: ignore[call-arg]


def test_metric_series_reports_unavailable_without_crashing():
    s = MetricSeries(metric="free_cash_flow", unavailable_reason="no matching XBRL tag")
    assert s.available is False
    assert s.unavailable_reason
