"""Domain types.

Pydantic rather than plain dataclasses for one specific reason: QuestionResult
and Evidence are parsed from *LLM output*, and a malformed structured response
is an expected failure mode, not a bug. `model_validate` turns that into a
catchable ValidationError instead of a KeyError three frames later.

The purely internal types (Company, Filing, MetricPoint) could be dataclasses;
they are models too so that one serialisation story covers the whole app.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator

Confidence = Literal["high", "medium", "low"]
"""Deliberately coarse. The spec forbids invented precision like '83/100' --
a three-level scale is honest about what an LLM reading filings can support."""


# ── questions ─────────────────────────────────────────────────────────
class Question(BaseModel):
    """One investor question. Loaded from YAML; never hardcoded."""

    id: str = Field(min_length=1)
    question: str = Field(min_length=1)

    @field_validator("id")
    @classmethod
    def _slug(cls, v: str) -> str:
        if not v.replace("_", "").replace("-", "").isalnum():
            raise ValueError(f"question id {v!r} must be alphanumeric/-/_")
        return v


# ── company & filings ─────────────────────────────────────────────────
class Company(BaseModel):
    cik: str  # zero-padded to 10, the form SEC URLs expect
    ticker: str
    name: str
    sic_description: str | None = None

    @property
    def cik_int(self) -> int:
        return int(self.cik)


class Filing(BaseModel):
    accession_number: str  # e.g. 0000950170-25-000123
    form: str  # 10-K, 10-Q, 8-K ...
    filing_date: date
    report_date: date | None = None
    primary_document: str | None = None
    url: str | None = None


# ── financial facts ───────────────────────────────────────────────────
class MetricPoint(BaseModel):
    fiscal_year: int
    fiscal_period: str  # FY, Q1 ...
    value: float
    unit: str = "USD"
    tag: str | None = None  # the XBRL tag this came from -- traceability
    accession_number: str | None = None


class MetricSeries(BaseModel):
    """One normalised metric over time.

    `tag` on each point matters: two companies report revenue under different
    XBRL tags, and when a number looks wrong the first question is always
    'which tag did this come from?'.
    """

    metric: str
    points: list[MetricPoint] = Field(default_factory=list)
    unavailable_reason: str | None = None
    """Set when the metric could not be resolved. A missing metric must degrade
    the report, never crash the run."""

    @property
    def available(self) -> bool:
        return bool(self.points)


# ── analysis output ───────────────────────────────────────────────────
class Evidence(BaseModel):
    """A traceable citation. The LLM must return these, not just prose."""

    source_type: str  # filing_text | xbrl_fact | metadata
    excerpt: str
    filing_type: str | None = None
    filing_date: str | None = None
    accession_number: str | None = None
    section: str | None = None
    source_url: str | None = None


class QuestionResult(BaseModel):
    id: str
    question: str
    conclusion: str
    assessment: str | None = None
    confidence: Confidence = "low"
    evidence: list[Evidence] = Field(default_factory=list)
    counter_evidence: list[Evidence] = Field(default_factory=list)
    unanswered: list[str] = Field(default_factory=list)
    error: str | None = None
    """Set when this question could not be answered. One failed question must
    not abort the other six."""
    rejected_citations: int = 0
    """How many citations failed verification. Kept in the result rather than
    only in the log: how often a model fabricates on a given filing is the most
    useful reliability signal this tool produces."""


class FinancialSnapshot(BaseModel):
    fiscal_years: list[int] = Field(default_factory=list)
    series: list[MetricSeries] = Field(default_factory=list)


class AnalysisReport(BaseModel):
    company: Company
    years: int
    generated_at: date
    results: list[QuestionResult] = Field(default_factory=list)
    financials: FinancialSnapshot | None = None
    filings_examined: list[Filing] = Field(default_factory=list)
