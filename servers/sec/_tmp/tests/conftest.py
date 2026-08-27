import os

import django
import httpx
import pytest

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
os.environ.setdefault("SEC_USER_AGENT", "DueDiligence/0.1 (test@example.com)")
django.setup()

from sec_service.http import SecHttpClient
from sec_service.settings_sec import SecSettings

UA = "DueDiligence/0.1 (test@example.com)"

TICKER_MAP = {
    "0": {"cik_str": 789019, "ticker": "MSFT", "title": "MICROSOFT CORP"},
    "1": {"cik_str": 1652044, "ticker": "GOOGL", "title": "Alphabet Inc."},
    "2": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
}

SUBMISSIONS = {
    "name": "MICROSOFT CORP",
    "tickers": ["MSFT"],
    "exchanges": ["Nasdaq"],
    "sic": "7372",
    "sicDescription": "Services-Prepackaged Software",
    "fiscalYearEnd": "0630",
    "filings": {
        "recent": {
            "accessionNumber": [
                "0000950170-25-100235",
                "0000950170-24-087843",
                "0000950170-24-000001",
                "0000950170-19-000001",
            ],
            "form": ["10-K", "10-K", "10-K/A", "10-K"],
            "filingDate": ["2025-07-30", "2024-07-30", "2024-08-01", "2019-08-01"],
            "reportDate": ["2025-06-30", "2024-06-30", "2024-06-30", "2019-06-30"],
            "primaryDocument": ["msft-20250630.htm", "msft-20240630.htm", "amend.htm", "old.htm"],
            "primaryDocDescription": ["10-K", "10-K", "10-K/A", "10-K"],
            "size": [1000, 2000, 300, 400],
        },
        "files": [],
    },
}


class MemoryCache:
    """A stand-in for Django's cache. Same three-method surface, so the tests
    exercise the real caching code path without touching the filesystem."""

    def __init__(self):
        self.store: dict = {}

    def get(self, key, default=None):
        return self.store.get(key, default)

    def set(self, key, value, timeout=None):
        self.store[key] = value


@pytest.fixture
def settings() -> SecSettings:
    # A huge rate so tests never actually sleep.
    return SecSettings(user_agent=UA, requests_per_second=10_000)


@pytest.fixture
def transport_calls() -> list[httpx.Request]:
    return []


@pytest.fixture
def cache() -> MemoryCache:
    return MemoryCache()


@pytest.fixture
def client(settings, transport_calls, cache) -> SecHttpClient:
    def handler(request: httpx.Request) -> httpx.Response:
        transport_calls.append(request)
        url = str(request.url)
        if "company_tickers.json" in url:
            return httpx.Response(200, json=TICKER_MAP)
        if "/submissions/" in url:
            return httpx.Response(200, json=SUBMISSIONS)
        if url.endswith(".htm"):
            return httpx.Response(200, content=b"<html>10-K body</html>")
        return httpx.Response(404)

    http = httpx.Client(
        transport=httpx.MockTransport(handler), headers={"User-Agent": settings.user_agent}
    )
    return SecHttpClient(settings, client=http, cache=cache)
