"""Config. The SEC User-Agent check is not pedantry: SEC blocks automated
requests without a descriptive one, and the failure is a 403 far downstream."""

import pytest

from duediligence.config import ConfigError, Settings

GOOD_UA = "DueDiligence/0.1 (test@example.com)"


def test_requires_user_agent(monkeypatch):
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    with pytest.raises(ConfigError, match="SEC_USER_AGENT is not set"):
        Settings.from_env(load_dotenv=False)


def test_rejects_user_agent_without_contact(monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", "python-requests/2.0")
    with pytest.raises(ConfigError, match="no contact address"):
        Settings.from_env(load_dotenv=False)


def test_defaults(monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", GOOD_UA)
    for k in (
        "DUEDILIGENCE_LLM_BASE_URL",
        "DUEDILIGENCE_LLM_MODEL",
        "DUEDILIGENCE_LLM_API_KEY",
        "DUEDILIGENCE_CACHE_DIR",
    ):
        monkeypatch.delenv(k, raising=False)
    s = Settings.from_env(load_dotenv=False)
    assert s.sec_user_agent == GOOD_UA
    assert s.llm_base_url == "https://openrouter.ai/api/v1"
    assert s.llm_api_key is None
    assert str(s.cache_dir) == ".cache/duediligence"
    assert s.sec_rate_limit_per_sec <= 10  # SEC's published ceiling


def test_env_overrides(monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", GOOD_UA)
    monkeypatch.setenv("DUEDILIGENCE_LLM_BASE_URL", "http://localhost:8080/v1")
    monkeypatch.setenv("DUEDILIGENCE_LLM_MODEL", "local-model")
    s = Settings.from_env(load_dotenv=False)
    assert s.llm_base_url == "http://localhost:8080/v1"
    assert s.llm_model == "local-model"
