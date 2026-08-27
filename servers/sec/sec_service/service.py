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
from .sections import estimate_tokens, extract_toc, slice_section
from .settings_sec import SecSettings
from .xbrl import catalogue, latest_fiscal_year, series

COMPANY_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"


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

    def _resolve_filing(self, ticker: str, accession_number: str):
        # An empty argument used to produce " is not a filing for MSFT", which
        # tells the caller nothing about what went wrong. Name the problem.
        if not (accession_number or "").strip():
            raise LookupError(
                "accession_number is empty. Get one from list_filings, e.g. 0000950170-25-100235."
            )
        ref = self.companies.find(ticker)
        matches = [
            f
            for f in self.filings.list(ref.cik, limit=None)
            if f.accession_number == accession_number
        ]
        if not matches:
            raise LookupError(
                f"{accession_number!r} is not a filing for {ref.ticker}. Call list_filings first."
            )
        return ref, matches[0]

    # ── filing text ──────────────────────────────────────────────────
    def get_filing_toc(self, ticker: str, accession_number: str) -> dict[str, Any]:
        """The filing's table of contents: anchors and their labels.

        Cheap by design -- 743 tokens for Microsoft, 3,190 for JPMorgan, against
        92,824 and 294,303 for the filings themselves. Read this first, decide
        which section you need, then fetch only that one.
        """
        ref, filing = self._resolve_filing(ticker, accession_number)
        raw = self.filings.document(ref.cik, filing).decode("utf-8", "replace")
        toc = extract_toc(raw)
        return {
            "accession_number": filing.accession_number,
            "form": filing.form,
            "filing_date": filing.filing_date,
            "count": len(toc),
            "sections": [{"anchor": e.anchor, "label": e.label} for e in toc],
        }

    def get_filing_section(
        self, ticker: str, accession_number: str, anchor: str, max_tokens: int = 30_000
    ) -> dict[str, Any]:
        """One section's text, by anchor from get_filing_toc.

        max_tokens is a guard, not a suggestion. A caller that picks a
        structural anchor gets a third of the document; truncating loudly beats
        returning it.
        """
        ref, filing = self._resolve_filing(ticker, accession_number)
        raw = self.filings.document(ref.cik, filing).decode("utf-8", "replace")
        toc = extract_toc(raw)
        try:
            text = slice_section(raw, anchor, toc)
        except KeyError:
            raise LookupError(
                f"anchor {anchor!r} is not in this filing's table of contents; "
                f"call get_filing_toc first"
            ) from None

        label = next((e.label for e in toc if e.anchor == anchor), anchor)
        tokens = estimate_tokens(text)
        truncated = tokens > max_tokens
        if truncated:
            text = text[: max_tokens * 4]

        return {
            "accession_number": filing.accession_number,
            "form": filing.form,
            "filing_date": filing.filing_date,
            "anchor": anchor,
            "label": label,
            "estimated_tokens": min(tokens, max_tokens),
            "truncated": truncated,
            "text": text,
        }

    # ── XBRL facts ───────────────────────────────────────────────────
    def _facts(self, cik: str) -> dict:
        """The raw Company Facts payload. 4.9MB for Microsoft -- it stays on
        this side of the boundary and is never returned to a caller."""
        from .http import TTL_COMPANY_FACTS

        url = COMPANY_FACTS_URL.format(cik=str(int(cik)).zfill(10))
        return self.http.get_json(url, ttl=TTL_COMPANY_FACTS).get("facts", {}).get("us-gaap", {})

    def get_company_facts(self, ticker: str, years: int = 5) -> dict[str, Any]:
        """A CATALOGUE of what is available, not the facts themselves."""
        ref = self.companies.find(ticker)
        out = catalogue(self._facts(ref.cik), years)
        out["company"] = {"cik": ref.cik, "ticker": ref.ticker, "name": ref.name}
        return out

    def get_metric_history(self, ticker: str, metric: str, years: int = 5) -> dict[str, Any]:
        """One metric over time. Around ten numbers, not five megabytes."""
        ref = self.companies.find(ticker)
        facts = self._facts(ref.cik)
        # Anchor to the company's latest fiscal year, or a metric whose tag was
        # abandoned years ago returns stale data that looks current.
        out = series(facts, metric, years, latest_fiscal_year(facts))
        out["company"] = {"cik": ref.cik, "ticker": ref.ticker, "name": ref.name}
        return out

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
            raise LookupError(
                f"{accession_number!r} is not a filing for {ref.ticker}. Call list_filings first."
            )
        filing = matches[0]
        body = self.filings.document(ref.cik, filing)
        return {
            "accession_number": filing.accession_number,
            "form": filing.form,
            "filing_date": filing.filing_date,
            "url": filing.document_url(ref.cik),
            "bytes": len(body),
            "note": "Body withheld by design; use get_filing_toc then get_filing_section.",
        }
