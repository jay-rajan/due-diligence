"""Caching, rate limiting, and SEC's error responses."""

import time

import httpx
import pytest
from sec_mcp.cache import IMMUTABLE, DiskCache
from sec_mcp.filings import FilingIndex
from sec_mcp.http import (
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


def test_expired_entry_is_refetched(tmp_path):
    cache = DiskCache(tmp_path)
    cache.put("k", b"body", "k")
    assert cache.get("k", ttl=3600) is not None
    time.sleep(0.02)
    assert cache.get("k", ttl=0.01) is None, "past its TTL, must miss"


def test_immutable_entry_never_expires(tmp_path):
    cache = DiskCache(tmp_path)
    cache.put("k", b"body", "k")
    time.sleep(0.02)
    assert cache.get("k", ttl=IMMUTABLE) is not None


def test_corrupt_metadata_is_a_miss_not_a_crash(tmp_path):
    cache = DiskCache(tmp_path)
    cache.put("k", b"body", "k")
    meta = next(tmp_path.rglob("*.meta.json"))
    meta.write_text("{ not json")
    assert cache.get("k", ttl=3600) is None


def test_cache_survives_a_new_process(settings, tmp_path):
    """The point of a disk cache: a second CLI invocation reuses the first."""
    DiskCache(settings.cache_dir).put("k", b"persisted", "k")
    assert DiskCache(settings.cache_dir).get("k", ttl=3600).body == b"persisted"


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
    from sec_mcp.config import SecSettings

    assert SecSettings(user_agent="x@y").requests_per_second <= 10


# ── SEC error responses ───────────────────────────────────────────────
def _client_returning(status: int, settings):
    def handler(request):
        return httpx.Response(status)

    return SecHttpClient(settings, client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_404_raises_not_found(settings):
    with pytest.raises(SecNotFound):
        _client_returning(404, settings).get(URL, ttl=60)


def test_429_names_the_throttle_knob(settings):
    with pytest.raises(SecRateLimited, match="DUEDILIGENCE_SEC_RPS"):
        _client_returning(429, settings).get(URL, ttl=60)


def test_403_points_at_the_user_agent(settings):
    """403 from SEC is almost always a User-Agent problem, so the message says
    so and echoes the agent actually sent."""
    with pytest.raises(SecError, match="User-Agent"):
        _client_returning(403, settings).get(URL, ttl=60)


def test_500_raises(settings):
    with pytest.raises(SecError, match="500"):
        _client_returning(500, settings).get(URL, ttl=60)


def test_non_json_body_is_a_clear_error(settings):
    def handler(request):
        return httpx.Response(200, content=b"<html>maintenance</html>")

    c = SecHttpClient(settings, client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(SecError, match="did not return JSON"):
        c.get_json(URL, ttl=60)


def test_user_agent_header_is_sent(client, transport_calls):
    FilingIndex(client).history(CIK)
    assert "@" in transport_calls[0].headers["user-agent"]
