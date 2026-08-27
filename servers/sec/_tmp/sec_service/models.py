"""Types the server returns.

These are deliberately separate from the application's models. The two sides
exchange JSON across a process boundary, so each owns its own shape -- if they
shared a module we would have an import dependency and no real boundary at all.
"""

from __future__ import annotations

from pydantic import BaseModel


class CompanyRef(BaseModel):
    cik: str  # zero-padded to 10, the form SEC URLs need
    ticker: str
    name: str

    @property
    def cik_int(self) -> int:
        return int(self.cik)


class CompanyInfo(CompanyRef):
    sic: str | None = None
    sic_description: str | None = None
    fiscal_year_end: str | None = None
    exchanges: list[str] = []
    tickers: list[str] = []


class FilingRef(BaseModel):
    accession_number: str
    form: str
    filing_date: str  # ISO date; strings cross the wire cleanly
    report_date: str | None = None
    primary_document: str | None = None
    primary_doc_description: str | None = None
    size: int | None = None

    @property
    def accession_nodashes(self) -> str:
        return self.accession_number.replace("-", "")

    def index_url(self, cik: str) -> str:
        return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{self.accession_nodashes}/"

    def document_url(self, cik: str) -> str | None:
        if not self.primary_document:
            return None
        return self.index_url(cik) + self.primary_document
