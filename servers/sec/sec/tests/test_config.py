"""SEC policy now comes from Django settings rather than os.environ directly."""

import pytest
from django.test import override_settings

from sec_service.settings_sec import ConfigError, SecSettings

GOOD_UA = "DueDiligence/0.1 (test@example.com)"


@override_settings(SEC_USER_AGENT="")
def test_user_agent_is_required():
    with pytest.raises(ConfigError, match="SEC_USER_AGENT is not set"):
        SecSettings.from_django()


@override_settings(SEC_USER_AGENT="curl/8.0")
def test_user_agent_needs_a_contact_address():
    """SEC blocks generic agents; catching it here beats a 403 five layers down."""
    with pytest.raises(ConfigError, match="no contact address"):
        SecSettings.from_django()


@override_settings(SEC_USER_AGENT=GOOD_UA, SEC_REQUESTS_PER_SECOND=5.0)
def test_reads_from_django_settings():
    s = SecSettings.from_django()
    assert s.user_agent == GOOD_UA
    assert s.requests_per_second <= 10  # SEC's published ceiling


def test_default_rate_is_under_secs_ceiling():
    assert SecSettings(user_agent=GOOD_UA).requests_per_second <= 10
