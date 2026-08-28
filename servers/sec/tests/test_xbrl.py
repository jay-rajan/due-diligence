"""XBRL normalisation.

Every case here is behaviour observed in real SEC data. The fixtures are small,
but the tag changes and per-company differences are not invented.
"""

import pytest

from sec_service.xbrl import ALL_METRICS, METRIC_TAGS, catalogue, series


def fact(fy, val, form="10-K", fp="FY", filed="2025-07-30", accn="a-1"):
    return {
        "fy": fy,
        "val": val,
        "form": form,
        "fp": fp,
        "filed": filed,
        "accn": accn,
        "end": f"{fy}-06-30",
    }


def facts(**tags):
    return {t: {"units": {"USD": entries}} for t, entries in tags.items()}


# ── the tag-change problem ────────────────────────────────────────────
def test_merges_across_a_tag_change():
    """Microsoft reported revenue under SalesRevenueNet through FY2017 and
    RevenueFromContractWithCustomerExcludingAssessedTax after ASC 606. A window
    spanning that must return one contiguous series, not a hole."""
    f = facts(
        SalesRevenueNet=[fact(2016, 85e9), fact(2017, 90e9)],
        RevenueFromContractWithCustomerExcludingAssessedTax=[fact(2018, 110e9), fact(2019, 125e9)],
    )
    s = series(f, "revenue", years=4)
    assert [p["fiscal_year"] for p in s["points"]] == [2016, 2017, 2018, 2019]
    assert len(s["tags_used"]) == 2


def test_preferred_tag_wins_where_both_have_a_year():
    f = facts(
        RevenueFromContractWithCustomerExcludingAssessedTax=[fact(2020, 100e9)],
        SalesRevenueNet=[fact(2020, 99e9)],  # stale duplicate
    )
    p = series(f, "revenue", 1)["points"][0]
    assert p["value"] == 100e9
    assert p["tag"] == "RevenueFromContractWithCustomerExcludingAssessedTax"


def test_different_companies_use_different_capex_tags():
    """Apple's older filings use PaymentsToAcquireProductiveAssets; Microsoft
    has never used it."""
    apple = facts(PaymentsToAcquireProductiveAssets=[fact(2013, 8e9)])
    msft = facts(PaymentsToAcquirePropertyPlantAndEquipment=[fact(2013, 4e9)])
    assert series(apple, "capex", 1)["points"][0]["value"] == 8e9
    assert series(msft, "capex", 1)["points"][0]["value"] == 4e9


# ── restatements ──────────────────────────────────────────────────────
def test_most_recently_filed_value_wins():
    """A fiscal year appears in its own filing and as a comparative in later
    ones. The company's current view is the later filing."""
    f = facts(
        NetIncomeLoss=[
            fact(2023, 70e9, filed="2023-07-27"),
            fact(2023, 72e9, filed="2025-07-30"),  # restated
        ]
    )
    assert series(f, "net_income", 1)["points"][0]["value"] == 72e9


def test_quarterly_and_non_10k_entries_are_ignored():
    f = facts(
        NetIncomeLoss=[
            fact(2024, 20e9, fp="Q1"),
            fact(2024, 88e9, fp="FY"),
            fact(2024, 99e9, form="8-K"),
        ]
    )
    pts = series(f, "net_income", 5)["points"]
    assert len(pts) == 1 and pts[0]["value"] == 88e9


# ── provenance ────────────────────────────────────────────────────────
def test_every_point_records_its_tag():
    """When a number looks wrong, the tag is the first question."""
    f = facts(OperatingIncomeLoss=[fact(2024, 109e9)])
    p = series(f, "operating_income", 1)["points"][0]
    assert p["tag"] == "OperatingIncomeLoss"
    assert p["accession_number"] == "a-1"


# ── derived metrics ───────────────────────────────────────────────────
def test_free_cash_flow_is_derived_and_says_so():
    """FCF is not a GAAP measure and has no XBRL tag. Stating the formula beats
    pretending to read one."""
    f = facts(
        NetCashProvidedByUsedInOperatingActivities=[fact(2024, 118e9)],
        PaymentsToAcquirePropertyPlantAndEquipment=[fact(2024, 44e9)],
    )
    s = series(f, "free_cash_flow", 1)
    assert s["formula"] == "operating_cash_flow - capex"
    assert s["points"][0]["value"] == pytest.approx(74e9)
    assert "-" in s["points"][0]["tag"]  # both source tags recorded


def test_free_cash_flow_unavailable_when_a_component_is_missing():
    f = facts(NetCashProvidedByUsedInOperatingActivities=[fact(2024, 118e9)])
    s = series(f, "free_cash_flow", 1)
    assert s["points"] == []
    assert "capex" in s["unavailable_reason"]


# ── graceful degradation ──────────────────────────────────────────────
def test_missing_metric_explains_itself_rather_than_raising():
    """One missing metric must degrade the report, never abort the run."""
    s = series({}, "revenue", 5)
    assert s["points"] == []
    assert "METRIC_TAGS" in s["unavailable_reason"]


def test_unknown_metric_lists_the_known_ones():
    s = series({}, "ebitda", 5)
    assert "unknown metric" in s["unavailable_reason"]
    assert "revenue" in s["unavailable_reason"]


# ── the catalogue ─────────────────────────────────────────────────────
def test_catalogue_reports_shape_not_data():
    """SEC's raw payload is ~1.3M tokens. The catalogue must not carry values."""
    f = facts(OperatingIncomeLoss=[fact(2024, 109e9)])
    c = catalogue(f, 5)
    blob = str(c)
    assert "109" not in blob  # no values
    entry = next(m for m in c["metrics"] if m["metric"] == "operating_income")
    assert entry["available"] and entry["fiscal_years"] == [2024]


def test_catalogue_covers_every_known_metric():
    c = catalogue({}, 5)
    assert [m["metric"] for m in c["metrics"]] == ALL_METRICS


def test_metric_tags_are_ordered_lists():
    """The mapping must stay extensible -- a bare string would silently work
    for one company and fail for the next."""
    assert all(isinstance(v, list) and v for v in METRIC_TAGS.values())


# ── staleness: the JPMorgan bug ───────────────────────────────────────
def test_abandoned_tag_reports_stale_rather_than_returning_old_data():
    """JPMorgan stopped using LongTermDebt after FY2013. Without an anchor, a
    5-year request returned FY2009-2013 and a report would have printed FY2009
    debt beside FY2025 revenue. A gap is bad; a silently wrong number is worse.
    """
    f = facts(
        LongTermDebt=[fact(2012, 250e9), fact(2013, 260e9)],
        NetIncomeLoss=[fact(2024, 50e9), fact(2025, 54e9)],
    )
    s = series(f, "debt", years=5, through=2025)
    assert s["points"] == []
    assert "stale" in s["unavailable_reason"]
    assert "FY2013" in s["unavailable_reason"]


def test_catalogue_anchors_every_metric_to_the_same_year():
    f = facts(
        LongTermDebt=[fact(2013, 260e9)],
        NetIncomeLoss=[fact(2024, 50e9), fact(2025, 54e9)],
    )
    c = catalogue(f, years=5)
    assert c["latest_fiscal_year"] == 2025
    debt = next(m for m in c["metrics"] if m["metric"] == "debt")
    ni = next(m for m in c["metrics"] if m["metric"] == "net_income")
    assert not debt["available"] and ni["fiscal_years"] == [2024, 2025]


def test_a_current_metric_is_unaffected_by_the_anchor():
    f = facts(NetIncomeLoss=[fact(y, 1e9) for y in range(2019, 2026)])
    s = series(f, "net_income", years=3, through=2025)
    assert [p["fiscal_year"] for p in s["points"]] == [2023, 2024, 2025]


# ── the fiscal-year bug ───────────────────────────────────────────────
def dur(start, end, val, filed, fy):
    """A duration fact. `fy` is the FILING's year, deliberately misleading."""
    return {"start": start, "end": end, "val": val, "form": "10-K", "fp": "FY",
            "filed": filed, "fy": fy, "accn": f"a-{fy}"}


def test_comparatives_in_one_filing_are_not_collapsed():
    """A 10-K carries two or three prior years, ALL stamped with the filing's
    fiscal year. NVIDIA's 10-K filed 2022-03-18 has FY2022, FY2021 and FY2020
    revenue every one tagged fy=2022. Keying on `fy` produced a table where
    FY2026 showed FY2024's number.
    """
    f = {"Revenues": {"units": {"USD": [
        dur("2021-02-01", "2022-01-30", 26.9e9, "2022-03-18", 2022),
        dur("2020-01-27", "2021-01-31", 16.7e9, "2022-03-18", 2022),
        dur("2019-01-28", "2020-01-26", 10.9e9, "2022-03-18", 2022),
    ]}}}
    pts = {p["fiscal_year"]: p["value"] for p in series(f, "revenue", 5)["points"]}
    assert pts == {2022: 26.9e9, 2021: 16.7e9, 2020: 10.9e9}


def test_fiscal_year_comes_from_the_period_end():
    """NVDA's FY2024 ends 2024-01-28; Microsoft's FY2025 ends 2025-06-30. The
    calendar year of the end date is how companies label their own years."""
    f = {"Revenues": {"units": {"USD": [
        dur("2023-01-30", "2024-01-28", 60.9e9, "2024-02-21", 2024),
    ]}}}
    assert series(f, "revenue", 1)["points"][0]["fiscal_year"] == 2024


def test_quarterly_facts_stamped_fy_are_rejected():
    """fp == 'FY' is not sufficient: SEC carries sub-annual figures with it.
    NVDA has a 2019-10-28 to 2020-01-26 entry marked fp=FY."""
    f = {"Revenues": {"units": {"USD": [
        dur("2019-01-28", "2020-01-26", 10.9e9, "2020-02-20", 2020),   # annual
        dur("2019-10-28", "2020-01-26", 3.1e9, "2020-02-20", 2020),    # a quarter
    ]}}}
    pts = series(f, "revenue", 5)["points"]
    assert len(pts) == 1 and pts[0]["value"] == 10.9e9


def test_instant_facts_have_no_start_and_are_kept():
    """Balance-sheet items are point-in-time and carry no start date."""
    f = {"CashAndCashEquivalentsAtCarryingValue": {"units": {"USD": [
        {"end": "2025-01-26", "val": 8.6e9, "form": "10-K", "fp": "FY",
         "filed": "2025-02-26", "fy": 2025, "accn": "a-1"},
    ]}}}
    assert series(f, "cash", 1)["points"][0]["fiscal_year"] == 2025


def test_a_restatement_still_wins_within_the_same_period():
    """Later filings restate earlier years; the company's current view wins."""
    f = {"Revenues": {"units": {"USD": [
        dur("2023-01-30", "2024-01-28", 60.9e9, "2024-02-21", 2024),
        dur("2023-01-30", "2024-01-28", 61.1e9, "2026-02-25", 2026),   # restated
    ]}}}
    assert series(f, "revenue", 1)["points"][0]["value"] == 61.1e9
