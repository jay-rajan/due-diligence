"""Markdown rendering.

NO LLM. This is the one place it would be most tempting -- "have the model
write it up nicely" -- and the most harmful:

  * It would re-introduce fabrication AFTER validation. Every quote is verified
    in step 7; a rewriting pass in step 8 could paraphrase a verified quote
    into an unverified one, and nothing checks it again.
  * The report would stop being reproducible. Same evidence, different prose
    each run. For a due-diligence artefact that is a defect, not a feature.
  * tests/test_workflow.py asserts the LLM is used at exactly one step. It
    would fail, which is exactly what that test is for.

The last thing that touches the output is deterministic. Everything here is a
pure function of the AnalysisReport.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from ..models import AnalysisReport, Evidence, MetricSeries, QuestionResult

CONFIDENCE_NOTE = {
    "high": "supported by multiple verified citations",
    "medium": "partially supported",
    "low": "weak or missing evidence",
}


def render_markdown(report: AnalysisReport) -> str:
    parts = [
        _header(report),
        *[_question(i, r) for i, r in enumerate(report.results, 1)],
        _financials(report),
        _sources(report),
        _method(report),
    ]
    return "\n".join(p for p in parts if p).rstrip() + "\n"


def _header(r: AnalysisReport) -> str:
    c = r.company
    rejected = sum(q.rejected_citations for q in r.results)
    lines = [
        f"# DueDiligence — {c.name} ({c.ticker})",
        "",
        (
            f"CIK {c.cik}"
            + (f" · {c.sic_description}" if c.sic_description else "")
            + f" · {r.years}-year analysis · generated {r.generated_at}"
        ),
        "",
    ]
    if rejected:
        # Prominent on purpose. A reader must know the model claimed sources it
        # could not back, even though those claims never reached the page.
        warning = (
            f"> **{rejected} citation(s) were rejected** as unverifiable against "
            f"the filings and are not shown. Conclusions resting on them are "
            f"weaker than their stated confidence suggests."
        )
        lines += [warning, ""]
    return "\n".join(lines)


def _question(n: int, r: QuestionResult) -> str:
    title = r.id.replace("_", " ").title()
    out = [f"## {n}. {title}", "", f"*{r.question}*", ""]

    if r.error:
        out += [f"**Could not answer.** {r.error}", ""]
        return "\n".join(out)

    out += ["### Conclusion", "", r.conclusion or "_No conclusion produced._", ""]
    note = CONFIDENCE_NOTE.get(r.confidence, "")
    out += [f"**Confidence: {r.confidence}**" + (f" — {note}" if note else ""), ""]

    if r.assessment:
        out += ["### Assessment", "", r.assessment, ""]
    if r.evidence:
        out += ["### Evidence", "", *[_cite(e) for e in r.evidence], ""]
    if r.counter_evidence:
        out += ["### Counter-evidence", "", *[_cite(e) for e in r.counter_evidence], ""]
    if r.unanswered:
        out += ["### Open questions", "", *[f"- {u}" for u in r.unanswered], ""]
    return "\n".join(out)


def _cite(e: Evidence) -> str:
    """One citation, carrying its own provenance.

    Every quote here was verified verbatim against the source the workflow
    fetched. That is what makes them quotable rather than paraphrase.
    """
    where = " · ".join(
        x for x in (e.filing_type, e.filing_date, e.section, e.accession_number) if x
    )
    quote = e.excerpt.strip().replace("\n", " ")
    if len(quote) > 400:
        quote = quote[:400].rsplit(" ", 1)[0] + "…"
    body = f"- > {quote}"
    if where:
        link = f"[{where}]({e.source_url})" if e.source_url else where
        body += f"\n  <br>— {link}"
    return body


def _financials(r: AnalysisReport) -> str:
    fin = r.financials
    if fin is None or not fin.fiscal_years:
        return ""
    years = fin.fiscal_years
    head = "| Metric | " + " | ".join(f"FY{y}" for y in years) + " |"
    rule = "|---|" + "---|" * len(years)
    rows = [_metric_row(s, years) for s in sorted(fin.series, key=lambda s: s.metric)]
    note = "_Figures in millions USD."
    if any(x.metric == "free_cash_flow" and x.available for x in fin.series):
        note += (
            " Free cash flow is derived as operating cash flow minus capital "
            "expenditures; it is not a GAAP measure and has no XBRL tag."
        )
    out = ["## Financial Snapshot", "", head, rule, *rows, "", note + "_"]
    return "\n".join(out) + "\n"


def _metric_row(s: MetricSeries, years: list[int]) -> str:
    label = s.metric.replace("_", " ").title()
    if not s.available:
        # An unavailable metric is SHOWN, with its reason. Omitting the row
        # would let a reader assume it was zero, or never looked for.
        why = (s.unavailable_reason or "unavailable").split(".")[0][:60]
        return f"| {label} | " + " | ".join(["—"] * len(years)) + f" | <!-- {why} -->"
    by_year = {p.fiscal_year: p.value for p in s.points}
    cells = [
        f"{by_year[y] / 1e6:,.0f}" if y in by_year else "—" for y in years
    ]
    return f"| {label} | " + " | ".join(cells) + " |"


def _sources(r: AnalysisReport) -> str:
    if not r.filings_examined:
        return ""
    rows = [
        f"- {f.form} filed {f.filing_date}"
        + (f" (period ending {f.report_date})" if f.report_date else "")
        + f" — `{f.accession_number}`"
        + (f"  \n  {f.url}" if f.url else "")
        for f in r.filings_examined
    ]
    return "\n".join(["## Sources", "", *rows, ""])


def _method(r: AnalysisReport) -> str:
    """State how the report was produced. A reader assessing whether to trust
    it needs to know what was and was not checked."""
    unavailable = (
        [s.metric for s in r.financials.series if not s.available] if r.financials else []
    )
    lines = [
        "## Method",
        "",
        "- Filings and financial facts retrieved from SEC EDGAR through an MCP server.",
        (
            "- Financial metrics come from XBRL company facts, not from filing "
            "text. Each figure carries the XBRL tag it was taken from."
        ),
        (
            "- Each question was answered from evidence selected for it; the "
            "model was given no other context."
        ),
        (
            "- **Every quotation was verified verbatim against the retrieved "
            "filing text.** Citations that could not be verified were removed."
        ),
        (
            "- No numeric scoring. Confidence is a three-level scale, because "
            "that is what reading filings supports."
        ),
    ]
    if unavailable:
        lines.append(
            f"- Metrics unavailable for this company: {', '.join(sorted(unavailable))}."
        )
    return "\n".join(lines) + "\n"


def default_path(ticker: str, when: date | None = None) -> str:
    day = when or datetime.now(tz=UTC).date()   # explicit tz: filenames must not drift
    return f"reports/{ticker.upper()}-{day.isoformat()}.md"
