"""Filing text: table of contents, and section slicing.

The division of labour here is the point. This module does only MECHANICAL
work -- find the anchors, slice between them, strip markup. It does not try to
decide which section answers a question, and it carries no canonical map of
Item numbers to section names.

That decision is made one layer up, by an LLM given the extracted table of
contents. Measured on real filings, that beats both alternatives:

    question "What are management's stated priorities?"
      keyword scoring   -> Cybersecurity, Controls   (wrong; "risk management",
                           "our management, including the chief executive")
      canonical map     -> MD&A                      (right, but only for items
                           someone remembered to list)
      LLM + this TOC    -> MD&A                      (right, and for JPM it also
                           found "Firmwide Risk Management" and "Competition",
                           bank-specific sections no map would contain)

The TOC costs 743 tokens for Microsoft and 3,190 for JPMorgan, against 92,824
and 294,303 for the whole filings. Routing is nearly free; the filing is not.
"""

from __future__ import annotations

import html as html_mod
import re
from dataclasses import dataclass

# Anchors that are navigation scaffolding rather than content. Slicing from
# "Part I" returns a third of the document, which defeats the whole exercise.
STRUCTURAL = re.compile(
    r"^(part\s+[ivx]+|table\s+of\s+contents|index|back\s+to\s+top|top|\d+|page\s*\d*)\.?$",
    re.IGNORECASE,
)

_A_TAG = re.compile(r'<a\b[^>]*href="#([^"]+)"[^>]*>(.*?)</a>', re.DOTALL | re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")
_IX_META = re.compile(r"<ix:(header|hidden).*?</ix:\1>", re.DOTALL | re.IGNORECASE)
_SCRIPT = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.DOTALL | re.IGNORECASE)
_RUNNING_HEADER = re.compile(r"^(table of contents\s*)+", re.IGNORECASE)

CHARS_PER_TOKEN = 4  # crude but stable; used only for budgeting, never billing


@dataclass(frozen=True)
class TocEntry:
    anchor: str
    label: str
    offset: int
    """Byte offset of the anchor target in the raw HTML."""


def strip_html(fragment: str) -> str:
    """Markup -> readable text.

    ix:header and ix:hidden go FIRST. They are inline-XBRL metadata blocks that
    sit at the top of every modern filing, and stripping tags without removing
    them yields several thousand characters of taxonomy URIs before any prose:

        10-K FY false 0000789019 P2Y P5Y http://fasb.org/us-gaap/2024#Derivative...
    """
    s = _IX_META.sub(" ", fragment)
    s = _SCRIPT.sub(" ", s)
    s = _TAG.sub(" ", s)
    s = html_mod.unescape(s)
    s = re.sub(r"[ \t\xa0]+", " ", s)
    s = re.sub(r"\n\s*\n\s*\n+", "\n\n", s)
    return s.strip()


def extract_toc(raw: str) -> list[TocEntry]:
    """Resolve internal TOC links to anchor targets, in document order.

    Both halves of a link are needed. Filers split roughly evenly:

        MSFT   href="#item_1a_risk_factors"  text="Risk Factors"
        AAPL   href="#i719388195b38..."      text="Item 1A."

    So the href is meaningless half the time and the label carries the meaning;
    we keep the label and use the href only to locate the target.
    """
    entries: list[TocEntry] = []
    seen: set[str] = set()

    for href, inner in _A_TAG.findall(raw):
        if href in seen:
            continue
        label = re.sub(r"\s+", " ", html_mod.unescape(_TAG.sub("", inner))).strip()
        if not label or len(label) > 90 or STRUCTURAL.match(label):
            continue
        target = re.search(rf'\b(?:id|name)="{re.escape(href)}"', raw)
        if not target:
            continue  # a link with no destination in this document
        seen.add(href)
        entries.append(TocEntry(anchor=href, label=label, offset=target.start()))

    entries.sort(key=lambda e: e.offset)
    return entries


def slice_section(raw: str, anchor: str, toc: list[TocEntry] | None = None) -> str:
    """Text from `anchor` up to the next anchor in document order."""
    toc = toc if toc is not None else extract_toc(raw)
    by_anchor = {e.anchor: i for i, e in enumerate(toc)}
    if anchor not in by_anchor:
        raise KeyError(anchor)

    i = by_anchor[anchor]
    start = toc[i].offset
    end = toc[i + 1].offset if i + 1 < len(toc) else len(raw)

    # Start after the anchor tag itself, or the text opens with `id="..."`.
    gt = raw.find(">", start)
    if 0 <= gt < end:
        start = gt + 1

    text = strip_html(raw[start:end])
    # Some filers place the anchor just before a running page header.
    return _RUNNING_HEADER.sub("", text).strip()


def estimate_tokens(text: str) -> int:
    return len(text) // CHARS_PER_TOKEN
