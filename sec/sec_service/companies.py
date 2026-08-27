"""Ticker/name -> CIK resolution, and company metadata."""

from __future__ import annotations

import logging

from .http import TTL_SUBMISSIONS, TTL_TICKER_MAP, SecError, SecHttpClient, SecNotFound
from .models import CompanyInfo, CompanyRef

log = logging.getLogger(__name__)

TICKER_MAP_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"


def _pad(cik: int | str) -> str:
    """SEC URLs want a 10-digit zero-padded CIK; the ticker map gives an int."""
    return str(int(cik)).zfill(10)


class CompanyLookup:
    def __init__(self, http: SecHttpClient):
        self.http = http
        self._by_ticker: dict[str, CompanyRef] | None = None

    def _load_map(self, refresh: bool = False) -> dict[str, CompanyRef]:
        if self._by_ticker is not None and not refresh:
            return self._by_ticker
        raw = self.http.get_json(TICKER_MAP_URL, ttl=TTL_TICKER_MAP, refresh=refresh)
        # SEC returns {"0": {cik_str, ticker, title}, "1": {...}} -- an object
        # keyed by stringified index, not a list. Do not assume ordering.
        out: dict[str, CompanyRef] = {}
        for row in raw.values():
            try:
                ref = CompanyRef(
                    cik=_pad(row["cik_str"]), ticker=row["ticker"].upper(), name=row["title"]
                )
            except (KeyError, ValueError, TypeError):
                continue
            out[ref.ticker] = ref
        if not out:
            raise SecError("company_tickers.json parsed to zero entries")
        self._by_ticker = out
        return out

    def find(self, ticker_or_name: str, *, refresh: bool = False) -> CompanyRef:
        """Exact ticker first, then a case-insensitive name substring match."""
        by_ticker = self._load_map(refresh=refresh)
        key = ticker_or_name.strip().upper()

        if key in by_ticker:
            return by_ticker[key]

        needle = ticker_or_name.strip().lower()
        matches = [c for c in by_ticker.values() if needle in c.name.lower()]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            # Prefer an exact name match before giving up as ambiguous.
            exact = [c for c in matches if c.name.lower() == needle]
            if len(exact) == 1:
                return exact[0]
            names = ", ".join(f"{c.ticker} ({c.name})" for c in matches[:5])
            raise SecError(
                f"{ticker_or_name!r} matched {len(matches)} companies: {names}"
                + (" ..." if len(matches) > 5 else "")
            )
        raise SecNotFound(f"no SEC company matches {ticker_or_name!r}")

    def info(self, cik: str, *, refresh: bool = False) -> CompanyInfo:
        data = self.http.get_json(
            SUBMISSIONS_URL.format(cik=_pad(cik)), ttl=TTL_SUBMISSIONS, refresh=refresh
        )
        tickers = data.get("tickers") or []
        return CompanyInfo(
            cik=_pad(cik),
            ticker=(tickers[0] if tickers else "").upper(),
            name=data.get("name", ""),
            sic=data.get("sic"),
            sic_description=data.get("sicDescription"),
            fiscal_year_end=data.get("fiscalYearEnd"),
            exchanges=data.get("exchanges") or [],
            tickers=[t.upper() for t in tickers],
        )
