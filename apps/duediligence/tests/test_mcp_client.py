"""The MCP client, and the workflow steps that use it.

No subprocess and no network: a fake client stands in for the session. That is
possible precisely because the workflow depends on the small `call(name, **kw)`
seam rather than on SEC, MCP or Django.
"""

import pytest

from duediligence.config import Settings
from duediligence.mcp import McpError, SecMcpClient, ToolSpec
from duediligence.models import Question
from duediligence.workflow import AnalysisRequest, Workflow

SETTINGS = Settings(sec_user_agent="DueDiligence/0.1 (test@example.com)")
QUESTIONS = [Question(id="business", question="What does it do?")]

COMPANY = {
    "cik": "0000789019",
    "ticker": "MSFT",
    "name": "MICROSOFT CORP",
    "sic_description": "Services-Prepackaged Software",
}
FILINGS = {
    "filings": [
        {
            "accession_number": "0000950170-25-100235",
            "form": "10-K",
            "filing_date": "2025-07-30",
            "report_date": "2025-06-30",
            "primary_document": "msft-20250630.htm",
            "url": "https://sec.gov/x.htm",
        },
    ]
}
TOC = {
    "sections": [
        {"anchor": "item_1_business", "label": "Business"},
        {"anchor": "item_1a_risk_factors", "label": "Risk Factors"},
    ]
}


class FakeMcp:
    """Stands in for a live session. Records calls so tests can assert on what
    the workflow asked for, which is the interesting part."""

    def __init__(self, responses=None, fail=None):
        self.calls: list[tuple[str, dict]] = []
        self.responses = responses or {
            "find_company": COMPANY,
            "list_filings": FILINGS,
            "get_filing_toc": TOC,
        }
        self.fail = fail

    def call(self, name, **kw):
        # Spine steps now qualify their tool names ("sec.find_company") so they
        # cannot be captured by a second server publishing the same name.
        bare = name.split(".", 1)[-1]
        self.calls.append((bare, kw))
        if self.fail and bare == self.fail:
            raise McpError(f"{bare} exploded")
        return self.responses[bare]

    def list_tools(self, *, refresh: bool = False) -> dict:
        return {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None


def make(mcp=None, years=5) -> Workflow:
    return Workflow(
        AnalysisRequest(ticker="MSFT", years=years), SETTINGS, QUESTIONS, mcp=mcp or FakeMcp()
    )


# ── the steps ─────────────────────────────────────────────────────────
def test_resolve_company_maps_the_tool_result():
    wf = make()
    wf._step_resolve_company()
    company = wf.state.company
    assert company is not None
    assert company.cik == "0000789019"
    assert company.name == "MICROSOFT CORP"


def test_list_filings_passes_the_requested_window():
    fake = FakeMcp()
    wf = make(fake, years=3)
    wf._step_resolve_company()
    wf._step_list_filings()
    name, kwargs = fake.calls[-1]
    assert name == "list_filings"
    assert kwargs["years"] == 3 and kwargs["form"] == "10-K"


def test_list_filings_parses_dates():
    wf = make()
    wf._step_resolve_company()
    wf._step_list_filings()
    f = wf.state.filings[0]
    assert f.report_date is not None
    assert f.filing_date.year == 2025 and f.report_date.month == 6


def test_no_filings_is_an_error_not_an_empty_report():
    """Silently producing an empty analysis would be worse than failing."""
    wf = make(FakeMcp({"find_company": COMPANY, "list_filings": {"filings": []}}))
    wf._step_resolve_company()
    with pytest.raises(McpError, match="no 10-K filings"):
        wf._step_list_filings()


def test_fetch_filings_gets_tocs_not_documents():
    """The capability boundary, asserted: the workflow must never ask for a
    filing body. TOCs are 580-2,107 tokens; filings are 52,000-294,303."""
    fake = FakeMcp()
    wf = make(fake)
    wf._step_resolve_company()
    wf._step_list_filings()
    wf._step_fetch_filings()
    asked = {name for name, _ in fake.calls}
    assert "get_filing_toc" in asked
    assert "get_filing_section" not in asked  # that is milestone 5's job
    assert wf.state.tocs["0000950170-25-100235"][0]["label"] == "Business"


def test_a_tool_failure_propagates_rather_than_being_swallowed():
    wf = make(FakeMcp(fail="find_company"))
    with pytest.raises(McpError, match="exploded"):
        wf._step_resolve_company()


# ── the client's own contract ─────────────────────────────────────────
def test_toolspec_reports_required_arguments():
    spec = ToolSpec("get_filing", "Metadata.\nMore.", {"required": ["ticker", "accession_number"]})
    assert spec.required == ["ticker", "accession_number"]
    assert spec.summary().startswith("get_filing(ticker, accession_number) -- Metadata.")


def test_unknown_tool_is_rejected_before_the_wire(monkeypatch):
    c = SecMcpClient()
    monkeypatch.setattr(
        c, "list_tools", lambda **kw: {"find_company": ToolSpec("find_company", "", {})}
    )
    with pytest.raises(McpError, match="no tool named 'nope'"):
        c.call("nope")


def test_missing_required_argument_is_rejected_before_the_wire(monkeypatch):
    """The server's schema is already in hand -- a round trip to be told what we
    could have checked locally is waste."""
    c = SecMcpClient()
    spec = ToolSpec("get_filing", "", {"required": ["ticker", "accession_number"]})
    monkeypatch.setattr(c, "list_tools", lambda **kw: {"get_filing": spec})
    with pytest.raises(McpError, match=r"requires \['accession_number'\]"):
        c.call("get_filing", ticker="MSFT")


def test_endpoint_defaults_to_a_running_local_server(monkeypatch):
    """The client never spawns a server. Managing another program's lifecycle
    is a supervisor's job, not an application's."""
    monkeypatch.delenv("DUEDILIGENCE_MCP_ENDPOINT", raising=False)
    assert SecMcpClient().endpoint == "http://localhost:8080"
    assert SecMcpClient("http://elsewhere:9000").endpoint == "http://elsewhere:9000"


def test_endpoint_can_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("DUEDILIGENCE_MCP_ENDPOINT", "http://sec.internal:8080")
    assert SecMcpClient().endpoint == "http://sec.internal:8080"


def test_unreachable_server_explains_how_to_start_it():
    c = SecMcpClient("http://127.0.0.1:1")     # nothing listens on port 1
    with pytest.raises(McpError, match="cannot reach the MCP server"):
        c.list_tools()
