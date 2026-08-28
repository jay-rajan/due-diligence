"""XBRL company facts, normalised into comparable metrics.

Two things make this harder than a dictionary lookup, both observed in real
SEC data rather than imagined:

  1. THE SAME COMPANY CHANGES TAGS OVER TIME. Microsoft reported revenue under
     `SalesRevenueNet` through FY2017 and
     `RevenueFromContractWithCustomerExcludingAssessedTax` from FY2018 (the
     ASC 606 adoption). A five-year window that straddles the change needs
     both tags merged, or it silently returns a hole.

  2. DIFFERENT COMPANIES USE DIFFERENT TAGS FOR THE SAME THING. Apple's older
     capital expenditure is `PaymentsToAcquireProductiveAssets`; Microsoft has
     never used it and reports `PaymentsToAcquirePropertyPlantAndEquipment`.

So each metric maps to an ORDERED list of candidate tags, and a series is
assembled by merging them: earlier candidates win where both have a year. Every
point records which tag it came from, because when a number looks wrong the
first question is always "which tag is this?".

METRIC_TAGS is data, and deliberately easy to extend. It will be wrong for some
company you have not tried yet; that is the nature of XBRL, not a defect in the
mapping.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

log = logging.getLogger(__name__)

# Ordered by preference. First tag that has a value for a fiscal year wins.
METRIC_TAGS: dict[str, list[str]] = {
    "revenue": [
        "RevenueFromContractWithCustomerExcludingAssessedTax",  # ASC 606, FY2018+
        "RevenueFromContractWithCustomerIncludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",  # pre-ASC 606
    ],
    "operating_income": ["OperatingIncomeLoss"],
    "net_income": ["NetIncomeLoss", "ProfitLoss"],
    "operating_cash_flow": [
        "NetCashProvidedByUsedInOperatingActivities",
        "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
    ],
    "capex": [
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "PaymentsToAcquireProductiveAssets",  # Apple, pre-2014
    ],
    "research_and_development": ["ResearchAndDevelopmentExpense"],
    "cash": [
        "CashAndCashEquivalentsAtCarryingValue",
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
    ],
    "debt": ["LongTermDebtNoncurrent", "LongTermDebt", "LongTermDebtAndCapitalLeaseObligations"],
}

# Derived, not tagged. Free cash flow has no XBRL tag because it is not a GAAP
# measure -- companies define it differently in their own MD&A. We state our
# definition rather than pretend to read one.
DERIVED: dict[str, tuple[str, list[str]]] = {
    "free_cash_flow": ("operating_cash_flow - capex", ["operating_cash_flow", "capex"]),
}

ALL_METRICS = sorted([*METRIC_TAGS, *DERIVED])


@dataclass(frozen=True)
class Point:
    fiscal_year: int
    value: float
    unit: str
    tag: str
    accession_number: str | None = None
    end: str | None = None

    def as_dict(self) -> dict:
        return {
            "fiscal_year": self.fiscal_year,
            "value": self.value,
            "unit": self.unit,
            "tag": self.tag,
            "accession_number": self.accession_number,
            "period_end": self.end,
        }


MIN_ANNUAL_DAYS = 300
MAX_ANNUAL_DAYS = 400


def _fiscal_year(end: str) -> int:
    """The calendar year the period ENDS in.

    NOT the entry's `fy` field. `fy` is the fiscal year of the FILING, and a
    10-K carries two or three comparative years all stamped with the filing's
    year. NVIDIA's 10-K filed 2022-03-18 contains FY2022, FY2021 and FY2020
    revenue -- every one of them tagged fy=2022. Keying on `fy` collapsed them
    and produced a table where FY2026 showed FY2024's number.

    Period end is unambiguous, and matches how companies label their own years:
    NVDA's FY2024 ends 2024-01-28, Microsoft's FY2025 ends 2025-06-30.
    """
    return int(end[:4])


def _is_annual(e: dict) -> bool:
    """Reject sub-annual facts.

    `fp == "FY"` is not sufficient: SEC carries quarterly figures stamped FY
    (NVDA has a 2019-10-28 to 2020-01-26 entry with fp=FY). A duration fact must
    actually span a year. Instant facts -- balance-sheet items like cash and
    debt -- have no start date and are point-in-time by nature.
    """
    start, end = e.get("start"), e.get("end")
    if not end:
        return False
    if not start:
        return True                      # instant fact
    from datetime import date

    try:
        days = (date.fromisoformat(end) - date.fromisoformat(start)).days
    except ValueError:
        return False
    return MIN_ANNUAL_DAYS <= days <= MAX_ANNUAL_DAYS


def _annual_points(facts: dict, tag: str) -> dict[int, Point]:
    """Annual figures for one tag, keyed by the fiscal year the period ENDS in.

    A year can appear many times -- in its own 10-K and as a comparative in the
    next two -- so the most recently FILED value wins, which is the company's
    current view of it after any restatement.
    """
    node = facts.get(tag)
    if not node:
        return {}
    best: dict[int, tuple[str, Point]] = {}
    for unit, entries in node.get("units", {}).items():
        for e in entries:
            if e.get("form") not in ("10-K", "10-K/A") or e.get("fp") != "FY":
                continue
            if not _is_annual(e):
                continue
            val, filed, end = e.get("val"), e.get("filed") or "", e.get("end")
            if val is None:
                continue
            fy = _fiscal_year(end)
            prev = best.get(fy)
            if prev is None or filed > prev[0]:
                best[fy] = (
                    filed,
                    Point(fy, float(val), unit, tag, e.get("accn"), end),
                )
    return {fy: p for fy, (_, p) in best.items()}


def latest_fiscal_year(facts: dict) -> int | None:
    """The company's most recent fiscal year, across every tag we know about.

    Needed as an ANCHOR. Without it, "the last 5 points that exist" silently
    returns ancient data for a tag a company abandoned: JPMorgan stopped using
    `LongTermDebt` after FY2013, so a 5-year request returned 2009-2013 and a
    report would have printed FY2009 debt beside FY2025 revenue.
    """
    best: int | None = None
    for tags in METRIC_TAGS.values():
        for tag in tags:
            for fy in _annual_points(facts, tag):
                if best is None or fy > best:
                    best = fy
    return best


def series(facts: dict, metric: str, years: int = 5, through: int | None = None) -> dict:
    """One normalised metric over the last `years` fiscal years.

    `through` anchors the window to the company's latest fiscal year. A metric
    whose most recent value predates that window is reported as unavailable and
    STALE rather than returned -- silently mixing a 2009 figure into a 2025
    report is worse than a gap.
    """
    if metric in DERIVED:
        return _derived(facts, metric, years, through)
    tags = METRIC_TAGS.get(metric)
    if tags is None:
        return {
            "metric": metric,
            "points": [],
            "unavailable_reason": f"unknown metric. Known: {ALL_METRICS}",
        }

    merged: dict[int, Point] = {}
    used: list[str] = []
    for tag in tags:  # earlier candidates win
        found = _annual_points(facts, tag)
        if found:
            used.append(tag)
        for fy, p in found.items():
            merged.setdefault(fy, p)

    if not merged:
        return {
            "metric": metric,
            "points": [],
            "unavailable_reason": (
                f"none of {tags} carry annual data for this company. "
                f"The mapping in METRIC_TAGS may need a tag it uses instead."
            ),
        }

    anchor = through if through is not None else max(merged)
    window = range(anchor - years + 1, anchor + 1)
    keep = [fy for fy in sorted(merged) if fy in window]
    if not keep:
        newest = max(merged)
        return {
            "metric": metric,
            "tags_used": used,
            "points": [],
            "unavailable_reason": (
                f"stale: newest value is FY{newest}, outside the requested "
                f"FY{anchor - years + 1}-FY{anchor} window. The company likely "
                f"stopped using {used[0]!r}; METRIC_TAGS may need the tag it "
                f"uses now."
            ),
        }
    return {
        "metric": metric,
        "tags_used": used,
        "points": [merged[fy].as_dict() for fy in keep],
    }


def _derived(facts: dict, metric: str, years: int, through: int | None = None) -> dict:
    formula, needs = DERIVED[metric]
    parts = {n: series(facts, n, years + 1, through) for n in needs}
    missing = [n for n, s in parts.items() if not s["points"]]
    if missing:
        return {
            "metric": metric,
            "points": [],
            "formula": formula,
            "unavailable_reason": f"requires {missing}, which are unavailable",
        }
    by_year = {n: {p["fiscal_year"]: p for p in s["points"]} for n, s in parts.items()}
    common = sorted(set.intersection(*(set(v) for v in by_year.values())))[-years:]
    ocf, capex = by_year["operating_cash_flow"], by_year["capex"]
    return {
        "metric": metric,
        "formula": formula,
        "points": [
            {
                "fiscal_year": fy,
                "value": ocf[fy]["value"] - capex[fy]["value"],
                "unit": ocf[fy]["unit"],
                "tag": f"{ocf[fy]['tag']} - {capex[fy]['tag']}",
                "accession_number": ocf[fy]["accession_number"],
                "period_end": ocf[fy]["period_end"],
            }
            for fy in common
        ],
    }


def catalogue(facts: dict, years: int = 5) -> dict:
    """What is available, WITHOUT the data.

    SEC's Company Facts response for Microsoft is 4,881,196 bytes across 562
    us-gaap tags -- roughly 1.2M tokens. It cannot be returned to a model at any
    price, so this returns the shape instead: which metrics resolve, which
    fiscal years they cover, and which tag each came from. A caller reads this,
    then asks for the two or three metrics it actually wants.
    """
    anchor = latest_fiscal_year(facts)
    out = []
    for m in ALL_METRICS:
        s = series(facts, m, years, anchor)
        pts = s["points"]
        out.append(
            {
                "metric": m,
                "available": bool(pts),
                "fiscal_years": [p["fiscal_year"] for p in pts],
                "tags_used": s.get("tags_used") or ([s.get("formula")] if pts else []),
                "unavailable_reason": s.get("unavailable_reason"),
            }
        )
    return {
        "metrics": out,
        "known_metrics": ALL_METRICS,
        "latest_fiscal_year": anchor,
    }
