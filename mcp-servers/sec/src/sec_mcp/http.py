"""Rate-limited, cached HTTP access to SEC EDGAR.

Everything SEC's automated-access policy requires lives here:

  * a descriptive User-Agent with a contact address on every request
  * conservative pacing (SEC's ceiling is 10 req/s; we use 5)
  * caching, so the same document is never fetched twice

Rate limiting is a minimum-interval gate rather than a token bucket. A bucket
allows bursts, and a burst is exactly what gets an IP blocked -- there is no
upside to being fast here.
"""

from __future__ import annotations

import logging
import threading
import time

import httpx

from .cache import IMMUTABLE, DiskCache
from .config import SecSettings

log = logging.getLogger(__name__)

# TTLs by kind of resource. See cache.py for why this split matters.
TTL_TICKER_MAP = 24 * 3600.0
TTL_SUBMISSIONS = 6 * 3600.0
TTL_COMPANY_FACTS = 6 * 3600.0
TTL_DOCUMENT = IMMUTABLE


class SecError(Exception):
    """Any failure reaching or understanding SEC."""


class SecNotFound(SecError):
    pass


class SecRateLimited(SecError):
    pass


class RateLimiter:
    """Blocking minimum-interval gate. Thread-safe so a future async or
    threaded caller cannot accidentally defeat it."""

    def __init__(self, per_second: float):
        self.min_interval = 1.0 / per_second if per_second > 0 else 0.0
        self._lock = threading.Lock()
        self._last = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            sleep_for = self._last + self.min_interval - now
            if sleep_for > 0:
                time.sleep(sleep_for)
                now = time.monotonic()
            self._last = now


class SecHttpClient:
    def __init__(self, settings: SecSettings, *, client: httpx.Client | None = None):
        self.settings = settings
        self.cache = DiskCache(settings.cache_dir)
        self.limiter = RateLimiter(settings.requests_per_second)
        self._client = client or httpx.Client(
            timeout=settings.timeout_seconds,
            follow_redirects=True,
            headers={
                # SEC's stated requirement. A generic agent gets 403s.
                "User-Agent": settings.user_agent,
                "Accept-Encoding": "gzip, deflate",
            },
        )

    def get(self, url: str, *, ttl: float | None, refresh: bool = False) -> bytes:
        if not refresh:
            hit = self.cache.get(url, ttl)
            if hit is not None:
                log.debug("cache hit (%.0fs old): %s", hit.age_seconds, url)
                return hit.body

        self.limiter.wait()
        log.info("GET %s", url)
        try:
            resp = self._client.get(url)
        except httpx.HTTPError as e:
            raise SecError(f"request to {url} failed: {e}") from e

        if resp.status_code == 404:
            raise SecNotFound(f"not found: {url}")
        if resp.status_code == 429:
            raise SecRateLimited(f"SEC rate-limited us on {url}. Lower DUEDILIGENCE_SEC_RPS.")
        if resp.status_code == 403:
            raise SecError(
                f"SEC refused the request (403) for {url}. This is usually a "
                f"User-Agent problem; ours is {self.settings.user_agent!r}."
            )
        if resp.status_code >= 400:
            raise SecError(f"{resp.status_code} from {url}")

        self.cache.put(url, resp.content, url)
        return resp.content

    def get_json(self, url: str, *, ttl: float | None, refresh: bool = False) -> dict:
        import json

        raw = self.get(url, ttl=ttl, refresh=refresh)
        try:
            return json.loads(raw)
        except json.JSONDecodeError as e:
            raise SecError(f"{url} did not return JSON: {e}") from e

    def close(self) -> None:
        self._client.close()
