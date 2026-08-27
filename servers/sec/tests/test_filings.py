"""Filing metadata normalisation.

SEC returns the `recent` block as parallel arrays -- filing i is described by
index i across every array. Zipping them correctly is the whole parse, and
getting it wrong silently misattributes dates to accession numbers.
"""

from sec_service.filings import FilingIndex, _parse_recent

CIK = "0000789019"


def test_parallel_arrays_are_zipped_by_index(client):
    filings = FilingIndex(client).history(CIK).filings
    first = filings[0]
    assert first.accession_number == "0000950170-25-100235"
    assert first.form == "10-K"
    assert first.filing_date == "2025-07-30"
    assert first.report_date == "2025-06-30"
    assert first.primary_document == "msft-20250630.htm"


def test_form_filter_is_exact_so_amendments_are_excluded(client):
    """10-K/A is a different form. A caller who wants amendments must ask."""
    forms = {f.form for f in FilingIndex(client).list(CIK, form="10-K")}
    assert forms == {"10-K"}


def test_years_filter_drops_old_filings(client):
    recent = FilingIndex(client).list(CIK, form="10-K", years=5)
    assert all(f.filing_date >= "2020" for f in recent)
    assert "0000950170-19-000001" not in {f.accession_number for f in recent}


def test_results_are_newest_first(client):
    dates = [f.filing_date for f in FilingIndex(client).list(CIK, form="10-K")]
    assert dates == sorted(dates, reverse=True)


def test_limit(client):
    assert len(FilingIndex(client).list(CIK, limit=2)) == 2


def test_one_malformed_row_does_not_lose_the_others():
    """A single bad row must not cost us the whole filing history."""
    recent = {
        "accessionNumber": ["a-1", "a-2", "a-3"],
        "form": ["10-K", None, "10-Q"],  # row 2 is broken
        "filingDate": ["2025-01-01", "2025-01-02", "2025-01-03"],
    }
    out = _parse_recent(recent)
    assert [f.accession_number for f in out] == ["a-1", "a-2", "a-3"]
    assert out[1].form == ""  # degraded, not dropped


def test_short_arrays_do_not_raise():
    """SEC has been known to return ragged arrays; index out of range here
    would abort a whole analysis."""
    out = _parse_recent({"accessionNumber": ["a-1", "a-2"], "form": ["10-K"]})
    assert len(out) == 2 and out[1].form == ""


def test_truncated_flag_is_reported(client):
    """When SEC paginates older filings, callers must know the history is
    partial rather than assume completeness."""
    assert FilingIndex(client).history(CIK).truncated is False


def test_document_urls_are_built_correctly(client):
    f = FilingIndex(client).list(CIK, form="10-K")[0]
    assert f.accession_nodashes == "000095017025100235"
    assert f.document_url(CIK) == (
        "https://www.sec.gov/Archives/edgar/data/789019/000095017025100235/msft-20250630.htm"
    )


def test_document_is_downloaded(client):
    idx = FilingIndex(client)
    f = idx.list(CIK, form="10-K")[0]
    assert idx.document(CIK, f) == b"<html>10-K body</html>"
