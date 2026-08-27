"""Section extraction.

Every case here is something a real filing actually does. The synthetic HTML is
small, but each quirk was observed in MSFT, AAPL, GOOGL or JPM 10-Ks.
"""

import pytest

from sec_service.sections import (
    STRUCTURAL,
    estimate_tokens,
    extract_toc,
    slice_section,
    strip_html,
)

# Two link conventions, both real: MSFT uses a semantic href with the section
# NAME as text; AAPL uses an opaque href with "Item 1A." as text. Relying on
# either one alone finds nothing in half of all filings.
DOC = """<html>
<ix:header><ix:hidden>us-gaap:Revenue P5Y http://fasb.org/us-gaap/2024#Foo</ix:hidden></ix:header>
<a href="#part1">Part I</a>
<a href="#item_1_business">Business</a>
<a href="#i9f8a7b">Item 1A.</a>
<a href="#toc">Table of Contents</a>
<a href="#p3">3</a>
<a href="#nowhere">Dangling Link</a>
<div id="part1">PART I</div>
<div id="item_1_business">Item 1. Business We make software.</div>
<div id="i9f8a7b">Table of Contents Item 1A. Risk Factors We face competition.</div>
</html>"""


def test_toc_finds_both_link_conventions():
    labels = [e.label for e in extract_toc(DOC)]
    assert "Business" in labels  # semantic href, name as text  (MSFT style)
    assert "Item 1A." in labels  # opaque href, item as text    (AAPL style)


def test_structural_anchors_are_excluded():
    """Slicing from 'Part I' returns a third of the document, which defeats the
    point. JPM's router picked exactly this anchor when it was not filtered."""
    labels = [e.label for e in extract_toc(DOC)]
    assert "Part I" not in labels
    assert "Table of Contents" not in labels
    assert "3" not in labels  # bare page number


@pytest.mark.parametrize("label", ["Part I", "part ii", "Table of Contents", "7", "Page 12"])
def test_structural_pattern(label):
    assert STRUCTURAL.match(label)


@pytest.mark.parametrize("label", ["Business", "Item 1A.", "Risk Factors", "Competition"])
def test_real_sections_are_not_structural(label):
    assert not STRUCTURAL.match(label)


def test_link_without_a_target_is_dropped():
    assert "Dangling Link" not in [e.label for e in extract_toc(DOC)]


def test_toc_is_in_document_order():
    offsets = [e.offset for e in extract_toc(DOC)]
    assert offsets == sorted(offsets)


def test_ixbrl_metadata_is_stripped_first():
    """Without this the text opens with thousands of chars of taxonomy URIs."""
    out = strip_html(DOC)
    assert "fasb.org" not in out and "us-gaap:Revenue" not in out


def test_section_slices_to_the_next_anchor():
    text = slice_section(DOC, "item_1_business")
    assert "We make software" in text
    assert "We face competition" not in text  # that belongs to the next section


def test_anchor_tag_is_not_in_the_output():
    """Slicing from the anchor's byte offset would emit `id="..."` as text."""
    assert 'id="' not in slice_section(DOC, "item_1_business")


def test_running_page_header_is_trimmed():
    """Some filers place the anchor just before a repeated page header --
    observed in Alphabet's 10-K, where the section opened 'Table of Contents
    Alphabet ...' instead of at the heading."""
    assert slice_section(DOC, "i9f8a7b").startswith("Item 1A.")


def test_unknown_anchor_raises():
    with pytest.raises(KeyError):
        slice_section(DOC, "not-an-anchor")


def test_token_estimate_is_monotonic():
    assert estimate_tokens("x" * 400) == 100
    assert estimate_tokens("") == 0
