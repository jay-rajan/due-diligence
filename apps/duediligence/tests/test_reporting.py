"""Report rendering. Pure functions of an AnalysisReport -- no LLM, no network."""

from datetime import date

import pytest

from duediligence.models import (
    AnalysisReport,
    Company,
    Evidence,
    Filing,
    FinancialSnapshot,
    MetricPoint,
    MetricSeries,
    QuestionResult,
)
from duediligence.reporting.markdown import default_path, render_markdown

COMPANY = Company(cik="0000789019", ticker="MSFT", name="MICROSOFT CORP",
                  sic_description="Services-Prepackaged Software")
FILING = Filing(accession_number="0000950170-25-100235", form="10-K",
                filing_date=date(2025, 7, 30), report_date=date(2025, 6, 30),
                url="https://sec.gov/x.htm")
CITE = Evidence(source_type="filing_text", excerpt="We create platforms and applications.",
                filing_type="10-K", filing_date="2025-07-30", section="MD&A",
                accession_number="0000950170-25-100235", source_url="https://sec.gov/x.htm")


def report(
    results: list[QuestionResult] | None = None,
    financials: FinancialSnapshot | None = None,
) -> AnalysisReport:
    """Explicit parameters rather than **kwargs: a dict splat erases the types
    and the checker cannot tell `years` from `results`."""
    return AnalysisReport(
        company=COMPANY,
        years=3,
        generated_at=date(2026, 8, 28),
        filings_examined=[FILING],
        results=results or [],
        financials=financials,
    )


def test_renders_without_results():
    out = render_markdown(report())
    assert "# DueDiligence — MICROSOFT CORP (MSFT)" in out
    assert out.endswith("\n")


def test_question_sections_carry_conclusion_and_confidence():
    r = QuestionResult(id="moat", question="Q?", conclusion="It has scale.",
                       confidence="medium", evidence=[CITE])
    out = render_markdown(report([r]))
    assert "## 1. Moat" in out
    assert "It has scale." in out
    assert "**Confidence: medium**" in out


def test_every_citation_carries_its_provenance():
    """A quote without its filing, date, section and accession is not evidence."""
    out = render_markdown(report([
        QuestionResult(id="a", question="Q?", conclusion="C", evidence=[CITE])
    ]))
    for expected in ("10-K", "2025-07-30", "MD&A", "0000950170-25-100235"):
        assert expected in out, expected


def test_rejected_citations_are_announced_at_the_top():
    """A reader must know the model claimed sources it could not back, even
    though those claims never reached the page."""
    out = render_markdown(report([
        QuestionResult(id="a", question="Q?", conclusion="C", rejected_citations=2)
    ]))
    assert "2 citation(s) were rejected" in out.split("## 1.")[0]


def test_a_failed_question_says_so_instead_of_looking_empty():
    out = render_markdown(report([
        QuestionResult(id="risks", question="Q?", conclusion="",
                       error="the model returned an empty conclusion")
    ]))
    assert "Could not answer" in out
    assert "empty conclusion" in out


def test_unavailable_metrics_are_shown_not_omitted():
    """Omitting the row lets a reader assume the metric was zero, or never
    looked for. JPMorgan legitimately has no capex line."""
    fin = FinancialSnapshot(
        fiscal_years=[2024, 2025],
        series=[
            MetricSeries(metric="revenue", points=[
                MetricPoint(fiscal_year=2024, fiscal_period="FY", value=245_122_000_000),
                MetricPoint(fiscal_year=2025, fiscal_period="FY", value=281_724_000_000),
            ]),
            MetricSeries(metric="capex", unavailable_reason="no matching XBRL tag"),
        ],
    )
    out = render_markdown(report(financials=fin))
    assert "| Revenue | 245,122 | 281,724 |" in out
    assert "| Capex | — | — |" in out


def test_free_cash_flow_carries_its_definition():
    """It is not a GAAP measure and has no tag; stating our formula beats
    implying we read one."""
    fin = FinancialSnapshot(fiscal_years=[2025], series=[
        MetricSeries(metric="free_cash_flow", points=[
            MetricPoint(fiscal_year=2025, fiscal_period="FY", value=71_611_000_000)
        ])
    ])
    out = render_markdown(report(financials=fin))
    assert "operating cash flow minus capital expenditures" in out


def test_sources_list_every_filing_examined():
    out = render_markdown(report())
    assert "0000950170-25-100235" in out.split("## Sources")[1]


def test_method_section_states_what_was_verified():
    out = render_markdown(report())
    method = out.split("## Method")[1]
    assert "verified verbatim" in method
    assert "No numeric scoring" in method


def test_rendering_is_deterministic():
    """The same report must render identically. A due-diligence artefact that
    changes between runs is not an audit trail -- which is why this step has no
    LLM in it."""
    r = report([QuestionResult(id="a", question="Q?", conclusion="C",
                                       evidence=[CITE])])
    assert render_markdown(r) == render_markdown(r)


def test_long_quotes_are_truncated_on_a_word_boundary():
    long = Evidence(source_type="filing_text", excerpt="word " * 200)
    out = render_markdown(report([
        QuestionResult(id="a", question="Q?", conclusion="C", evidence=[long])
    ]))
    assert "…" in out


@pytest.mark.parametrize("ticker", ["msft", "MSFT"])
def test_default_path_normalises_the_ticker(ticker):
    assert default_path(ticker, date(2026, 8, 28)) == "reports/MSFT-2026-08-28.md"
