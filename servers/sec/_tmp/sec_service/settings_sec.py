"""SEC access policy, read from Django settings.

Kept as a small frozen object rather than reaching into django.conf.settings
everywhere: the service layer stays testable without Django configured, and
there is exactly one place that knows where the values come from.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class SecSettings:
    user_agent: str
    requests_per_second: float = 5.0
    """SEC publishes a 10 req/s ceiling. We sit at half. NOTE: this is a
    per-process limit -- see README -> Scaling for why that is not enough once
    more than one instance is running."""
    timeout_seconds: float = 30.0
    cache_dir: Path | None = None

    @classmethod
    def from_django(cls) -> SecSettings:
        from django.conf import settings

        ua = (settings.SEC_USER_AGENT or "").strip()
        if not ua:
            raise ConfigError(
                "SEC_USER_AGENT is not set. SEC requires a descriptive "
                "User-Agent with a contact address on automated requests.\n"
                "Set it in .env, or in ~/.config/duediligence/.env:\n"
                "  SEC_USER_AGENT=DueDiligence/0.1 (you@example.com)"
            )
        if "@" not in ua:
            raise ConfigError(f"SEC_USER_AGENT={ua!r} has no contact address.")
        return cls(
            user_agent=ua,
            # django.conf.settings is dynamically typed, so coerce at the
            # boundary rather than trusting whatever came out of the env.
            requests_per_second=float(settings.SEC_REQUESTS_PER_SECOND),
            timeout_seconds=float(settings.SEC_TIMEOUT_SECONDS),
        )
