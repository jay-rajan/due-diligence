"""The server owns SEC policy, including the User-Agent requirement."""

import pytest
from sec_mcp.config import ConfigError, SecSettings


def test_user_agent_is_required(monkeypatch):
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    with pytest.raises(ConfigError, match="SEC_USER_AGENT is not set"):
        SecSettings.from_env(load_dotenv=False)


def test_user_agent_needs_a_contact_address(monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", "curl/8.0")
    with pytest.raises(ConfigError, match="no contact address"):
        SecSettings.from_env(load_dotenv=False)


def test_defaults_are_conservative(monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", "DueDiligence/0.1 (t@example.com)")
    monkeypatch.delenv("DUEDILIGENCE_SEC_RPS", raising=False)
    monkeypatch.delenv("DUEDILIGENCE_CACHE_DIR", raising=False)
    s = SecSettings.from_env(load_dotenv=False)
    assert s.requests_per_second <= 10
    assert str(s.cache_dir) == ".cache/duediligence"
