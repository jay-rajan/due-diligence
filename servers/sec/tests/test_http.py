"""Caching, rate limiting, and SEC's error responses."""

import time

import httpx
import pytest

from sec_service.filings import FilingIndex
from sec_service.http import (
    IMMUTABLE,
    TTL_DOCUMENT,
    RateLimiter,
    SecError,
    SecHttpClient,
    SecNotFound,
    SecRateLimited,
)

CIK = "0000789019"
URL = "https://data.sec.gov/thing.json"


# ── caching ───────────────────────────────────────────────────────────
def test_second_request_is_served_from_cache(client, transport_calls):
    client.get(URL.replace("thing.json", "submissions/CIK0000789019.json"), ttl=3600)
    n = len(transport_calls)
    client.get(URL.replace("thing.json", "submissions/CIK0000789019.json"), ttl=3600)
    assert len(transport_calls) == n, "cache hit should not touch the network"


def test_refresh_bypasses_the_cache(client, transport_calls):
    url = "https://data.sec.gov/submissions/CIK0000789019.json"
    client.get(url, ttl=3600)
    n = len(transport_calls)
    client.get(url, ttl=3600, refresh=True)
    assert len(transport_calls) == n + 1


def test_filing_documents_never_expire():
    """Accession numbers are never reused and documents never change, so this
    must be IMMUTABLE -- re-downloading an 8MB 10-K is pure waste."""
    assert TTL_DOCUMENT is IMMUTABLE


def test_ttl_is_passed_through_to_the_cache(client, cache):
    """Django spells 'never expire' as timeout=None, which is exactly the
    distinction we need: filing documents are immutable, lists are not."""
    recorded = {}
    original = cache.set
    cache.set = lambda k, v, timeout=None: (
        recorded.update(timeout=timeout),
        original(k, v, timeout),
    )

    client.get("https://data.sec.gov/submissions/CIK0000789019.json", ttl=3600)
    assert recorded["timeout"] == 3600


def test_documents_are_cached_forever(client, cache):
    recorded = {}
    original = cache.set
    cache.set = lambda k, v, timeout=None: (
        recorded.update(timeout=timeout),
        original(k, v, timeout),
    )

    client.get("https://www.sec.gov/Archives/edgar/data/789019/x/doc.htm", ttl=TTL_DOCUMENT)
    assert recorded["timeout"] is None, "accession numbers never change; never expire"


def test_cache_is_keyed_by_url(client, cache, transport_calls):
    a = "https://data.sec.gov/submissions/CIK0000789019.json"
    b = "https://www.sec.gov/files/company_tickers.json"
    client.get(a, ttl=3600)
    client.get(b, ttl=3600)
    assert len(cache.store) == 2, "different URLs must not collide"


# ── rate limiting ─────────────────────────────────────────────────────
def test_rate_limiter_enforces_minimum_interval():
    limiter = RateLimiter(per_second=50)  # 20ms apart
    start = time.monotonic()
    for _ in range(3):
        limiter.wait()
    assert time.monotonic() - start >= 0.04  # two gaps of 20ms


def test_rate_limiter_paces_below_secs_ceiling(settings):
    """SEC publishes 10 req/s. Our default must sit under it."""
    assert settings.requests_per_second <= 10_000  # fixture overrides for speed
    from sec_service.settings_sec import SecSettings

    assert SecSettings(user_agent="x@y").requests_per_second <= 10


# ── SEC error responses ───────────────────────────────────────────────
def _client_returning(status: int, settings, cache):
    """`cache` must be the per-test fixture. Without it these share the real
    Django cache, a previous test's entry satisfies the request, and the error
    path is never reached -- the test passes for the wrong reason."""

    def handler(request):
        return httpx.Response(status)

    return SecHttpClient(
        settings, client=httpx.Client(transport=httpx.MockTransport(handler)), cache=cache
    )


def test_404_raises_not_found(settings, cache):
    with pytest.raises(SecNotFound):
        _client_returning(404, settings, cache).get(URL, ttl=60)


def test_429_names_the_throttle_knob(settings, cache):
    with pytest.raises(SecRateLimited, match="DUEDILIGENCE_SEC_RPS"):
        _client_returning(429, settings, cache).get(URL, ttl=60)


def test_403_points_at_the_user_agent(settings, cache):
    """403 from SEC is almost always a User-Agent problem, so the message says
    so and echoes the agent actually sent."""
    with pytest.raises(SecError, match="User-Agent"):
        _client_returning(403, settings, cache).get(URL, ttl=60)


def test_500_raises(settings, cache):
    with pytest.raises(SecError, match="500"):
        _client_returning(500, settings, cache).get(URL, ttl=60)


def test_non_json_body_is_a_clear_error(settings, cache):
    def handler(request):
        return httpx.Response(200, content=b"<html>maintenance</html>")

    c = SecHttpClient(
        settings, client=httpx.Client(transport=httpx.MockTransport(handler)), cache=cache
    )
    with pytest.raises(SecError, match="did not return JSON"):
        c.get_json(URL, ttl=60)


def test_user_agent_header_is_sent(client, transport_calls):
    FilingIndex(client).history(CIK)
    assert "@" in transport_calls[0].headers["user-agent"]
