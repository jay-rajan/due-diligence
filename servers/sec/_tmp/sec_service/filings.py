"""Filing history and document retrieval.

SEC splits a company's filing history into a `recent` block (roughly the last
1000 filings) plus older paginated files. For a 5-year 10-K window `recent` is
always enough, so V1 reads only that and says so rather than silently
truncating -- see `FilingHistory.truncated`.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from pydantic import ValidationError

from .http import TTL_DOCUMENT, TTL_SUBMISSIONS, SecError, SecHttpClient
from .models import FilingRef

log = logging.getLogger(__name__)

SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"

# The `recent` block is a dict of parallel arrays -- filing i is described by
# index i across all of them. Zipping them is the whole parse.
_FIELDS = (
    "accessionNumber",
    "form",
    "filingDate",
    "reportDate",
    "primaryDocument",
    "primaryDocDescription",
    "size",
)


class FilingHistory:
    def __init__(self, filings: list[FilingRef], *, truncated: bool):
        self.filings = filings
        self.truncated = truncated
        """True when SEC paginated older filings that we did not read. Callers
        that need deep history must know this rather than assume completeness."""


def _parse_recent(recent: dict) -> list[FilingRef]:
    accessions = recent.get("accessionNumber") or []
    out: list[FilingRef] = []
    for i in range(len(accessions)):

        def at(field: str, i: int = i):
            seq = recent.get(field) or []
            return seq[i] if i < len(seq) else None

        try:
            out.append(
                FilingRef(
                    accession_number=accessions[i],
                    form=at("form") or "",
                    filing_date=at("filingDate") or "",
                    report_date=at("reportDate") or None,
                    primary_document=at("primaryDocument") or None,
                    primary_doc_description=at("primaryDocDescription") or None,
                    size=at("size"),
                )
            )
        except (ValidationError, TypeError, ValueError, IndexError):
            # One malformed row must not cost us the other 999. SEC arrays have
            # been ragged before; a filing we cannot parse is skipped loudly.
            log.warning("skipping unparseable filing at index %d", i)
    return out


class FilingIndex:
    def __init__(self, http: SecHttpClient):
        self.http = http

    def history(self, cik: str, *, refresh: bool = False) -> FilingHistory:
        data = self.http.get_json(
            SUBMISSIONS_URL.format(cik=str(int(cik)).zfill(10)),
            ttl=TTL_SUBMISSIONS,
            refresh=refresh,
        )
        filings = data.get("filings") or {}
        recent = filings.get("recent") or {}
        if not recent:
            raise SecError(f"submissions for CIK {cik} contained no recent filings")
        return FilingHistory(_parse_recent(recent), truncated=bool(filings.get("files")))

    def list(
        self,
        cik: str,
        *,
        form: str | None = None,
        years: int | None = None,
        limit: int | None = None,
        refresh: bool = False,
    ) -> list[FilingRef]:
        """Filter the history. `form` matches exactly, so '10-K' excludes
        '10-K/A' amendments -- a caller who wants those must ask."""
        hist = self.history(cik, refresh=refresh)
        out = hist.filings

        if form:
            want = form.strip().upper()
            out = [f for f in out if f.form.upper() == want]

        if years:
            cutoff = (datetime.now(tz=UTC).date() - timedelta(days=365 * years)).isoformat()
            out = [f for f in out if f.filing_date >= cutoff]

        out.sort(key=lambda f: f.filing_date, reverse=True)
        return out[:limit] if limit else out

    def document(self, cik: str, filing: FilingRef, *, refresh: bool = False) -> bytes:
        url = filing.document_url(cik)
        if not url:
            raise SecError(f"filing {filing.accession_number} has no primary document listed")
        # TTL_DOCUMENT is IMMUTABLE: accession numbers are never reused and the
        # document never changes, so this is cached forever.
        return self.http.get(url, ttl=TTL_DOCUMENT, refresh=refresh)
