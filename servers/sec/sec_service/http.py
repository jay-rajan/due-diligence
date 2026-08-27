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

import hashlib
import logging
import threading
import time

import httpx
from django.core.cache import cache as django_cache

from .settings_sec import SecSettings

log = logging.getLogger(__name__)

# TTLs by what a resource actually IS. Django's cache spells "never expire" as
# timeout=None, which happens to be exactly the distinction we need:
#
#   IMMUTABLE  a filing document, addressed by accession number. Accession
#              numbers are never reused and the document never changes, so
#              re-downloading an 8MB 10-K is pure waste.
#   TTL        the ticker map and submission history grow over time.
IMMUTABLE = None
TTL_TICKER_MAP = 24 * 3600
TTL_SUBMISSIONS = 6 * 3600
TTL_COMPANY_FACTS = 6 * 3600
TTL_DOCUMENT = IMMUTABLE

CACHE_PREFIX = "sec:"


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
    def __init__(
        self,
        settings: SecSettings,
        *,
        client: httpx.Client | None = None,
        cache=django_cache,
    ):
        self.settings = settings
        # Django's cache framework, not a bespoke one. Locally this is a file
        # cache; set REDIS_URL and it is shared across instances, which is what
        # makes horizontal scaling actually work.
        self.cache = cache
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
        key = CACHE_PREFIX + hashlib.sha256(url.encode()).hexdigest()
        if not refresh:
            hit = self.cache.get(key)
            if hit is not None:
                log.debug("cache hit: %s", url)
                return hit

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

        # timeout=None means "never expire" in Django's cache API.
        self.cache.set(key, resp.content, timeout=ttl)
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
