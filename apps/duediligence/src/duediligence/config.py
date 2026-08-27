"""Configuration, read once from the environment.

Vendor and model choices live here so business logic never mentions a provider.
Everything downstream takes a Settings object.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ENV_PREFIX = "DUEDILIGENCE_"
DEFAULT_CACHE = Path(".cache/duediligence")


class ConfigError(Exception):
    pass


USER_CONFIG = Path.home() / ".config" / "duediligence" / ".env"


def dotenv_candidates(start: Path | None = None) -> list[Path]:
    """Where to look for .env, nearest first.

    A project .env, then any ancestor directory, then a per-user file. The
    upward walk matters because this is a CLI you run from wherever the work
    is, not only from the project root -- and SEC_USER_AGENT is a property of
    *you*, not of a project, so ~/.config/duediligence/.env is its natural home.
    """
    here = (start or Path.cwd()).resolve()
    paths = [here / ".env", *(parent / ".env" for parent in here.parents)]
    paths.append(USER_CONFIG)
    return paths


def _apply_dotenv(path: Path) -> None:
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k, v = k.strip(), v.strip().strip("'\"")
        # First writer wins: nearest file beats a further one, and a real
        # environment variable beats every file.
        if k and v and k not in os.environ:
            os.environ[k] = v


def _load_dotenv(start: Path | None = None) -> list[Path]:
    """Load .env files, nearest first. Returns the ones actually read."""
    loaded = []
    for path in dotenv_candidates(start):
        if path.is_file():
            _apply_dotenv(path)
            loaded.append(path)
    return loaded


@dataclass(frozen=True)
class Settings:
    # SEC automated-access requirements
    sec_user_agent: str
    sec_rate_limit_per_sec: float = 5.0  # SEC asks for <= 10/s; stay well under
    cache_dir: Path = DEFAULT_CACHE

    # LLM -- any OpenAI-compatible endpoint
    llm_base_url: str = "https://openrouter.ai/api/v1"
    llm_api_key: str | None = None
    llm_model: str = "qwen/qwen3-coder-30b-a3b-instruct"

    @classmethod
    def from_env(cls, *, load_dotenv: bool = True) -> Settings:
        if load_dotenv:
            _load_dotenv()

        ua = os.environ.get("SEC_USER_AGENT", "").strip()
        if not ua:
            raise ConfigError(
                "SEC_USER_AGENT is not set. The SEC requires a descriptive "
                "User-Agent on automated requests and blocks generic ones.\n"
                "Set it in .env here, or in ~/.config/duediligence/.env to "
                "apply everywhere:\n"
                "  SEC_USER_AGENT=DueDiligence/0.1 (you@example.com)"
            )
        if "@" not in ua:
            raise ConfigError(
                f"SEC_USER_AGENT={ua!r} has no contact address. SEC expects "
                "something like 'DueDiligence/0.1 (you@example.com)'."
            )

        return cls(
            sec_user_agent=ua,
            sec_rate_limit_per_sec=float(os.environ.get(f"{ENV_PREFIX}SEC_RPS") or 5.0),
            cache_dir=Path(os.environ.get(f"{ENV_PREFIX}CACHE_DIR") or DEFAULT_CACHE),
            llm_base_url=os.environ.get(
                f"{ENV_PREFIX}LLM_BASE_URL", "https://openrouter.ai/api/v1"
            ),
            llm_api_key=os.environ.get(f"{ENV_PREFIX}LLM_API_KEY") or None,
            llm_model=os.environ.get(f"{ENV_PREFIX}LLM_MODEL", "qwen/qwen3-coder-30b-a3b-instruct"),
        )
