"""Server-side settings.

The server owns SEC access, so it owns the SEC credentials/policy too. The
calling application never sets a User-Agent -- it could not, it does not make
the requests.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_CACHE = Path(".cache/duediligence")
USER_CONFIG = Path.home() / ".config" / "duediligence" / ".env"


def _load_dotenv(start: Path | None = None) -> list[Path]:
    """Discover .env nearest-first: cwd, each ancestor, then the user config.

    Yes, this duplicates the loader in the application package. That is the
    honest cost of a real process boundary -- the two are separate
    distributions with no shared imports, and this server must work when run
    standalone by someone who has never installed the application. A shared
    utility package to save twenty lines would reintroduce exactly the coupling
    the boundary exists to prevent.
    """
    here = (start or Path.cwd()).resolve()
    loaded = []
    for path in [here / ".env", *(p / ".env" for p in here.parents), USER_CONFIG]:
        if not path.is_file():
            continue
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k, v = k.strip(), v.strip().strip("'\"")
            # First writer wins: nearer file beats further, real env beats all.
            if k and v and k not in os.environ:
                os.environ[k] = v
        loaded.append(path)
    return loaded


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class SecSettings:
    user_agent: str
    cache_dir: Path = DEFAULT_CACHE
    requests_per_second: float = 5.0
    """SEC publishes a 10 req/s ceiling. We sit at half that: the penalty for
    exceeding it is an IP block, and nothing here is latency-sensitive."""
    timeout_seconds: float = 30.0

    @classmethod
    def from_env(cls, *, load_dotenv: bool = True) -> SecSettings:
        if load_dotenv:
            _load_dotenv()
        ua = os.environ.get("SEC_USER_AGENT", "").strip()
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
            cache_dir=Path(os.environ.get("DUEDILIGENCE_CACHE_DIR") or DEFAULT_CACHE),
            requests_per_second=float(os.environ.get("DUEDILIGENCE_SEC_RPS") or 5.0),
        )
