"""MCP façade over the same service layer.

Every tool here is a thin call into SecService. That is the point: no logic
lives at this layer, so the MCP surface and the REST surface cannot drift.

Capability boundary design -- the reason these tools look the way they do:

    SEC's Company Facts response for Microsoft is 4,881,196 bytes across 562
    us-gaap tags. Roughly 1.2M tokens. It cannot be returned to a model at any
    price.

So there is no `dump_everything(ticker)` tool. Each tool answers a question and
returns the smallest thing that answers it. An MCP tool's return value lands in
someone's context window -- design the return, not just the call.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastmcp import FastMCP
from pydantic import Field

from sec_service.service import get_service

mcp = FastMCP(
    "sec",
    instructions=(
        "Authoritative SEC EDGAR data: company identity, filing history and "
        "filing metadata. Resolve a ticker first, then list filings. Filing "
        "bodies are never returned whole -- request a section."
    ),
)


@mcp.tool()
def find_company(
    ticker_or_name: Annotated[str, Field(min_length=1, description="Ticker like MSFT, or a company name.")],
) -> dict[str, Any]:
    """Resolve a ticker or company name to its SEC CIK and metadata.

    Call this before any other tool: everything else is keyed on the company.
    """
    return get_service().find_company(ticker_or_name)


@mcp.tool()
def list_filings(
    ticker: Annotated[str, Field(min_length=1, description="Stock ticker, e.g. MSFT.")],
    form: Annotated[str, Field(description="Exact form type. '10-K' excludes '10-K/A'.")] = "10-K",
    years: Annotated[int, Field(ge=1, le=20, description="How many years back.")] = 5,
    limit: Annotated[int, Field(ge=1, le=100, description="Maximum filings to return.")] = 20,
) -> dict[str, Any]:
    """List a company's filings of one form type, newest first.

    Returns six fields per filing, not SEC's full metadata payload.
    """
    return get_service().list_filings(ticker, form=form, years=years, limit=limit)


@mcp.tool()
def get_filing(
    ticker: Annotated[str, Field(min_length=1, description="Stock ticker, e.g. MSFT.")],
    accession_number: Annotated[
        str,
        Field(
            min_length=1,
            description="Accession number from list_filings, e.g. 0000950170-25-100235.",
        ),
    ],
) -> dict[str, Any]:
    """Metadata and size for one filing.

    Does NOT return the document body -- a 10-K is around 8.5MB of HTML.
    """
    return get_service().get_filing(ticker, accession_number)


@mcp.tool()
def get_filing_toc(
    ticker: Annotated[str, Field(min_length=1, description="Stock ticker, e.g. MSFT.")],
    accession_number: Annotated[str, Field(min_length=1, description="Accession number from list_filings, e.g. 0000950170-25-100235.")],
) -> dict[str, Any]:
    """List the filing's sections: an anchor and a human label for each.

    ALWAYS call this before get_filing_section. It is cheap -- around 700-3,000
    tokens -- and it tells you what this particular company actually calls its
    sections. Filings follow SEC's Item numbering, but companies add their own:
    JPMorgan has "Firmwide Risk Management" and "Competition" where Microsoft
    has neither.
    """
    return get_service().get_filing_toc(ticker, accession_number)


@mcp.tool()
def get_filing_section(
    ticker: Annotated[str, Field(min_length=1, description="Stock ticker, e.g. MSFT.")],
    accession_number: Annotated[str, Field(min_length=1, description="Accession number from list_filings, e.g. 0000950170-25-100235.")],
    anchor: Annotated[str, Field(min_length=1, description="Anchor from get_filing_toc. Not a section name.")],
    max_tokens: Annotated[
        int, Field(ge=500, le=60_000, description="Hard cap; the text is truncated above it.")
    ] = 30_000,
) -> dict[str, Any]:
    """Read ONE section of a filing.

    Never try to read a whole filing: they run from 52,000 to 294,000 tokens,
    and the largest exceed a 262K context window on their own. A single section
    is typically 400-28,000 tokens.

    Returns `truncated: true` if the section exceeded max_tokens -- usually a
    sign the anchor was a structural one like "Part I" rather than a section.
    """
    return get_service().get_filing_section(ticker, accession_number, anchor, max_tokens)
