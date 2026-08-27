"""Django settings for the SEC service.

This service is deliberately thin: no ORM models, no admin, no auth, no
migrations. Django is here for three things it does well and that we actually
need:

  1. A pluggable CACHE backend. Locally that is a file cache; on Cloud Run it
     is Redis with one setting changed. Our previous hand-rolled disk cache
     could not make that jump -- Cloud Run's filesystem is per-instance and
     ephemeral, so N instances meant N cold caches and N times the SEC traffic.
  2. An ASGI application we can mount the MCP server alongside, so one process
     serves both a REST API and MCP.
  3. Settings, logging and deployment conventions we do not have to invent.

If this service ever grows real persistence, Django is already here. Until
then, INSTALLED_APPS stays almost empty on purpose.
"""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    """Nearest-first .env discovery: cwd, ancestors, then the user config.

    Duplicated from the consuming application on purpose -- this service is a
    separate distribution and must work for someone who has never installed
    that application.
    """
    here = Path.cwd().resolve()
    candidates = [
        here / ".env",
        *(p / ".env" for p in here.parents),
        Path.home() / ".config" / "duediligence" / ".env",
    ]
    for path in candidates:
        if not path.is_file():
            continue
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k, v = k.strip(), v.strip().strip("'\"")
            if k and v and k not in os.environ:
                os.environ[k] = v


_load_dotenv()

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-not-a-secret")
DEBUG = os.environ.get("DJANGO_DEBUG", "").lower() in {"1", "true", "yes"}
ALLOWED_HOSTS = [h for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "*").split(",") if h]

INSTALLED_APPS = ["sec_service"]
MIDDLEWARE = ["django.middleware.common.CommonMiddleware"]
ROOT_URLCONF = "config.urls"
ASGI_APPLICATION = "config.asgi.application"
USE_TZ = True

# No database. Nothing here persists relational state; declaring one would only
# invite someone to start using it.
DATABASES = {}

# ── the cache: the reason Django is here ──────────────────────────────
# Two kinds of SEC resource, two policies (see sec_service/http.py):
#   filing documents  timeout=None  -- accession numbers are never reused
#   everything else   a real TTL    -- these grow over time
#
# Swap this one setting for Redis and the cache becomes shared across
# instances, which is what Cloud Run autoscaling requires.
_REDIS_URL = os.environ.get("REDIS_URL")
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": _REDIS_URL,
    }
    if _REDIS_URL
    else {
        "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
        "LOCATION": os.environ.get("DUEDILIGENCE_CACHE_DIR") or str(BASE_DIR / ".cache" / "sec"),
        # SEC filings are large; the default 300-entry cull would evict them.
        "OPTIONS": {"MAX_ENTRIES": 10_000},
    },
}

# ── SEC access policy ─────────────────────────────────────────────────
SEC_USER_AGENT = os.environ.get("SEC_USER_AGENT", "")
SEC_REQUESTS_PER_SECOND = float(os.environ.get("DUEDILIGENCE_SEC_RPS") or 5.0)
SEC_TIMEOUT_SECONDS = float(os.environ.get("DUEDILIGENCE_SEC_TIMEOUT") or 30.0)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": os.environ.get("LOG_LEVEL", "WARNING")},
}
