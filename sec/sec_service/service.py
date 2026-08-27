"""The service layer. Both façades call this and nothing else.

    REST  (Django views)  ─┐
                           ├─→  SecService  ─→  SEC EDGAR
    MCP   (FastMCP tools) ─┘

This is the whole argument for how MCP fits an application. MCP is a
*presentation layer for a capability*, not a replacement for your API and not a
place to put logic. If the MCP tools contained business logic the REST endpoints
did not, the two would drift, and you would have built two services.

Return shapes are plain dicts because both façades serialise to JSON anyway --
one to an HTTP response body, one into a JSON-RPC result.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from .companies import CompanyLookup
from .filings import FilingIndex
from .http import SecHttpClient
from .settings_sec import SecSettings


@lru_cache(maxsize=1)
def get_service() -> SecService:
    """One instance per process. The httpx client and rate limiter are meant to
    be shared -- a fresh limiter per request would defeat the pacing entirely."""
    return SecService(SecHttpClient(SecSettings.from_django()))


class SecService:
    def __init__(self, http: SecHttpClient):
        self.http = http
        self.companies = CompanyLookup(http)
        self.filings = FilingIndex(http)

    # ── company ──────────────────────────────────────────────────────
    def find_company(self, ticker_or_name: str) -> dict[str, Any]:
        ref = self.companies.find(ticker_or_name)
        info = self.companies.info(ref.cik)
        return info.model_dump()

    # ── filings ──────────────────────────────────────────────────────
    def list_filings(
        self, ticker: str, form: str = "10-K", years: int = 5, limit: int = 20
    ) -> dict[str, Any]:
        ref = self.companies.find(ticker)
        found = self.filings.list(ref.cik, form=form, years=years, limit=limit)
        return {
            "company": {"cik": ref.cik, "ticker": ref.ticker, "name": ref.name},
            "form": form,
            "years": years,
            "count": len(found),
            # Deliberately NOT the raw SEC payload. Each filing is six fields,
            # not the forty SEC returns -- an MCP tool's result lands in a
            # context window, so the return shape is part of the design.
            "filings": [
                {
                    "accession_number": f.accession_number,
                    "form": f.form,
                    "filing_date": f.filing_date,
                    "report_date": f.report_date,
                    "primary_document": f.primary_document,
                    "url": f.document_url(ref.cik),
                }
                for f in found
            ],
        }

    def get_filing(self, ticker: str, accession_number: str) -> dict[str, Any]:
        """Metadata plus size -- never the document body.

        A 10-K is ~8.5MB of HTML. Returning it would blow any context window
        and is exactly the mistake this boundary exists to prevent. Callers who
        need text ask for a section (milestone 4).
        """
        ref = self.companies.find(ticker)
        matches = [
            f
            for f in self.filings.list(ref.cik, limit=None)
            if f.accession_number == accession_number
        ]
        if not matches:
            raise LookupError(f"{accession_number} is not a filing for {ref.ticker}")
        filing = matches[0]
        body = self.filings.document(ref.cik, filing)
        return {
            "accession_number": filing.accession_number,
            "form": filing.form,
            "filing_date": filing.filing_date,
            "url": filing.document_url(ref.cik),
            "bytes": len(body),
            "note": "Body withheld by design; request a section instead.",
        }
