"""Ticker -> CIK resolution."""

import pytest

from sec_service.companies import CompanyLookup, _pad
from sec_service.http import SecError, SecNotFound


def test_cik_is_zero_padded_to_ten():
    """SEC URLs need the padded form; the ticker map gives a bare int."""
    assert _pad(789019) == "0000789019"
    assert _pad("789019") == "0000789019"
    assert _pad("0000789019") == "0000789019"


def test_find_by_ticker(client):
    c = CompanyLookup(client).find("MSFT")
    assert c.cik == "0000789019" and c.name == "MICROSOFT CORP"


def test_ticker_is_case_insensitive(client):
    assert CompanyLookup(client).find("msft").ticker == "MSFT"


def test_find_by_name_substring(client):
    assert CompanyLookup(client).find("Alphabet").ticker == "GOOGL"


def test_unknown_ticker_raises_not_found(client):
    with pytest.raises(SecNotFound, match="no SEC company matches"):
        CompanyLookup(client).find("NOTATICKER")


def test_ambiguous_name_lists_candidates(client):
    """'Inc.' matches two fixtures; the error must say which, not pick one."""
    with pytest.raises(SecError, match="matched 2 companies"):
        CompanyLookup(client).find("Inc.")


def test_ticker_map_is_fetched_once(client, transport_calls):
    lookup = CompanyLookup(client)
    lookup.find("MSFT")
    lookup.find("AAPL")
    lookup.find("GOOGL")
    assert sum("company_tickers" in str(r.url) for r in transport_calls) == 1


def test_company_info(client):
    info = CompanyLookup(client).info("0000789019")
    assert info.name == "MICROSOFT CORP"
    assert info.sic_description == "Services-Prepackaged Software"
    assert info.exchanges == ["Nasdaq"]
