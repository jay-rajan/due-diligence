"""Evidence assembly, question answering, and citation validation.

The three steps that involve the LLM, kept out of workflow.py so the pipeline
stays readable. Each is called by exactly one step and does nothing else.

The design commitment: the model is asked TWO bounded questions per user
question, and the workflow does everything in between and after.

    TOC labels  -> LLM: which sections?  -> anchors
    workflow: validate anchors, enforce budget, fetch, stamp provenance
    evidence    -> LLM: answer            -> structured result
    workflow: validate every citation resolves

An agent would be one conversation with an unbounded tool loop. This is exactly
two calls, always, with verified provenance.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

from .llm import LLMClient, LLMError
from .models import Confidence, Evidence, Question, QuestionResult

log = logging.getLogger(__name__)

# Anchors that are navigation, not content. Slicing from "Part I" returns a
# third of the document; the server filters these too, belt and braces.
STRUCTURAL = re.compile(r"^(part\s+[ivx]+|table of contents|index|\d+)\.?$", re.IGNORECASE)

PLAN_SYSTEM = (
    "You plan which tools to call to answer a question about a public company. "
    "Reply with JSON only:\n"
    '{"calls": [{"tool": "<exact tool name>", "args": {...}}], '
    '"insufficient": null}\n'
    "Rules:\n"
    "- Use ONLY tool names from the catalogue, exactly as written, including "
    "the server prefix.\n"
    "- Prefer the narrowest tool that answers the question. A tool returning "
    "one section beats one returning a whole document.\n"
    "- Choose at most 3 calls. Fewer is better.\n"
    "- If NO available tool can answer the question, return an EMPTY `calls` "
    "list and set `insufficient` to one sentence naming the missing data.\n"
    "- Do NOT pick a tool because its name sounds related. A tool that returns "
    "the wrong kind of data produces a confident wrong answer, which is worse "
    "than admitting the gap. Ask: would this tool's OUTPUT actually contain "
    "the answer?\n"
    "- Read the catalogue to see what IS covered; do not assume. What is NOT "
    "covered anywhere: share prices, market capitalisation, valuation "
    "multiples, analyst estimates, and peer or competitor data. A question "
    "needing those is insufficient no matter how the catalogue reads.\n"
    "- Anything listed under WHAT IS ALREADY AVAILABLE has been fetched "
    "already. Do not spend a call re-fetching it."
)

ROUTE_SYSTEM = (
    "You choose which sections of an SEC filing are needed to answer a question. "
    "Reply with JSON only: {\"anchors\": [\"<anchor>\", ...]}. Choose 1-3 anchors "
    "from the provided list, using their exact `anchor` values, never their labels. "
    "Prefer the fewest sections that can answer the question."
)

ANSWER_SYSTEM = (
    "You are a securities analyst. Answer the question using ONLY the numbered "
    "evidence provided. Reply with JSON only:\n"
    '{"conclusion": str, "assessment": str|null, '
    '"confidence": "high"|"medium"|"low", '
    '"evidence": [{"id": "E1", "quote": str}], '
    '"counter_evidence": [{"id": "E2", "quote": str}], '
    '"unanswered": [str]}\n'
    "Rules:\n"
    "- Every id MUST be one that appears in the evidence. NEVER invent an id.\n"
    "- Quote from the evidence; do not paraphrase into a quote.\n"
    "- If the evidence does not support an answer, say so in `unanswered` and "
    "set confidence to low. An honest gap is worth more than a guess.\n"
    "- Do not produce numeric scores. Confidence is the three-level scale only."
)


@dataclass
class EvidenceItem:
    """One numbered block, with the provenance the model must cite."""

    id: str
    kind: str                 # filing_text | xbrl_fact
    text: str
    filing_type: str | None = None
    filing_date: str | None = None
    accession_number: str | None = None
    section: str | None = None
    source_url: str | None = None

    def render(self) -> str:
        if self.kind == "xbrl_fact":
            return f"[{self.id}] XBRL fact\n{self.text}"
        head = " · ".join(
            x for x in (self.filing_type, self.filing_date, self.accession_number, self.section) if x
        )
        return f"[{self.id}] {head}\n{self.text}"

    def to_evidence(self, quote: str) -> Evidence:
        return Evidence(
            source_type=self.kind,
            excerpt=quote or self.text[:400],
            filing_type=self.filing_type,
            filing_date=self.filing_date,
            accession_number=self.accession_number,
            section=self.section,
            source_url=self.source_url,
        )


def metrics_evidence(financials, start_id: int = 1) -> list[EvidenceItem]:
    """Financial metrics as evidence blocks.

    ~300 tokens for nine metrics over five years. Item 8 Financial Statements
    says the same thing in ~34,000 tokens of HTML tables, which is why a numbers
    question must never be routed to filing text.
    """
    if financials is None:
        return []
    items: list[EvidenceItem] = []
    n = start_id
    for s in financials.series:
        if not s.available:
            continue
        rows = ", ".join(f"FY{p.fiscal_year}: {p.value:,.0f}" for p in s.points)
        tag = s.points[-1].tag if s.points else "?"
        items.append(
            EvidenceItem(
                id=f"E{n}",
                kind="xbrl_fact",
                text=f"{s.metric} ({s.points[0].unit}, XBRL tag {tag})\n  {rows}",
            )
        )
        n += 1
    return items


def choose_sections(
    llm: LLMClient, question: Question, sections: list[dict], limit: int = 3
) -> list[str]:
    """One bounded LLM call: which sections answer this question?

    Cheap -- the TOC is 580-2,107 tokens against 52,000-294,303 for a filing.
    The answer is validated against the anchor list, so a hallucinated anchor is
    dropped rather than followed.

    Keyword matching was measured at 3/7 on the default question set and failed
    'management' badly: the word is densest in "risk management" (0.56/1k) and
    sparsest in MD&A (0.19/1k), the section actually named after it.
    """
    usable = [s for s in sections if not STRUCTURAL.match(s.get("label", ""))]
    if not usable:
        return []
    catalogue = "\n".join(f'{{"anchor": "{s["anchor"]}", "label": "{s["label"]}"}}' for s in usable)
    try:
        resp = llm.complete(
            system=ROUTE_SYSTEM,
            user=f"QUESTION: {question.question}\n\nSECTIONS:\n{catalogue}",
            max_tokens=300,
        )
        picked = resp.json().get("anchors") or []
    except LLMError as e:
        log.warning("routing failed for %s: %s", question.id, e)
        return []                      # fail closed; the caller decides
    valid = {s["anchor"] for s in usable}
    return [a for a in picked if a in valid][:limit]


# Enough for a conclusion plus a dozen cited quotes. 3000 was too low: the
# risks question enumerates many risks with a quote each, and truncating it
# cost a whole answer. The guardrail caught it cleanly -- the limit was wrong,
# not the detection.
ANSWER_MAX_TOKENS = 8000


def plan_evidence(
    llm: LLMClient,
    question: Question,
    catalogue: dict,
    context: str = "",
    limit: int = 3,
) -> tuple[list[dict], str | None]:
    """One bounded call: which tools answer this question?

    Returns (validated calls, insufficient-reason). Calls naming a tool that
    does not exist are dropped -- the catalogue is the ground truth, not the
    model's memory of it.

    The catalogue is cheap: 3,770 tokens for 28 tools across two servers,
    against 13,000-28,000 for a single filing section. Deciding what to read
    costs far less than reading it.
    """
    if not catalogue:
        return [], "no tools are available"

    menu = "\n".join(
        json.dumps(
            {
                "tool": name,
                "description": (spec.description or "").strip()[:220],
                "required": spec.required,
                "properties": list(spec.input_schema.get("properties") or {}),
            }
        )
        for name, spec in sorted(catalogue.items())
    )
    user = f"QUESTION: {question.question}\n"
    if context:
        user += f"\nWHAT IS ALREADY AVAILABLE:\n{context}\n"
    user += f"\nTOOL CATALOGUE:\n{menu}"

    try:
        data = llm.complete(system=PLAN_SYSTEM, user=user, max_tokens=800).json()
    except LLMError as e:
        log.warning("planning failed for %s: %s", question.id, e)
        return [], None                   # fail closed; caller decides

    insufficient = data.get("insufficient")
    calls: list[dict] = []
    for entry in data.get("calls") or []:
        if not isinstance(entry, dict):
            continue
        tool = str(entry.get("tool") or "")
        if tool not in catalogue:
            log.warning("planner named a tool that does not exist: %r", tool)
            continue
        args = entry.get("args")
        missing = [r for r in catalogue[tool].required if r not in (args or {})]
        if missing:
            log.warning("planner omitted required args %s for %s", missing, tool)
            continue
        candidate = {"tool": tool, "args": dict(args or {})}
        if candidate in calls:
            # Planners repeat themselves; a duplicate call costs budget and
            # adds a second identical evidence block.
            log.warning("dropped duplicate planned call to %s", tool)
            continue
        calls.append(candidate)
        if len(calls) >= limit:
            break
    return calls, (str(insufficient) if insufficient else None)


def answer_question(
    llm: LLMClient,
    question: Question,
    items: list[EvidenceItem],
    max_tokens: int = ANSWER_MAX_TOKENS,
) -> QuestionResult:
    """The second bounded call: answer from the evidence, with citations."""
    if not items:
        return QuestionResult(
            id=question.id,
            question=question.question,
            conclusion="",
            confidence="low",
            unanswered=["No evidence could be gathered for this question."],
            error="no evidence",
        )
    body = "\n\n".join(i.render() for i in items)
    try:
        resp = llm.complete(
            system=ANSWER_SYSTEM,
            user=f"QUESTION: {question.question}\n\nEVIDENCE:\n{body}",
            max_tokens=max_tokens,
        )
        data = resp.json()
    except LLMError as e:
        # One question failing must not cost the other six.
        return QuestionResult(
            id=question.id, question=question.question, conclusion="",
            confidence="low", error=str(e),
        )

    by_id = {i.id: i for i in items}
    evidence, bad_a = _cited(data.get("evidence"), by_id)
    counter, bad_b = _cited(data.get("counter_evidence"), by_id)
    rejected = bad_a + bad_b
    confidence = _confidence(data.get("confidence"))

    unanswered = [str(u) for u in (data.get("unanswered") or [])]
    if rejected:
        # Say it in the report, not just the log. A conclusion that leaned on
        # citations we could not verify is weaker than the model claimed, and
        # the reader has to be told.
        unanswered.append(
            f"{len(rejected)} citation(s) were rejected as unverifiable: "
            + "; ".join(rejected[:4])
        )
        if not evidence:
            confidence = "low"

    conclusion = str(data.get("conclusion") or "").strip()
    # An empty answer is a FAILURE, not a successful nothing. Reporting it as a
    # blank pass is how two of seven questions silently vanished from a run --
    # the worst outcome for a tool whose job is to say what it does not know.
    error = None
    if not conclusion and not unanswered:
        error = "the model returned an empty conclusion with no stated gaps"
        confidence = "low"

    return QuestionResult(
        id=question.id,
        question=question.question,
        conclusion=conclusion,
        assessment=data.get("assessment") or None,
        confidence=confidence,
        evidence=evidence,
        counter_evidence=counter,
        unanswered=unanswered,
        rejected_citations=len(rejected),
        error=error,
    )


def _confidence(raw: object) -> Confidence:
    """Coerce to the three-level scale.

    Explicit returns rather than a set membership test, so the type narrows to
    the Literal without a cast. A model that invents '83/100' or 'very high'
    gets floored to low, not trusted.
    """
    v = str(raw or "").strip().lower()
    if v == "high":
        return "high"
    if v == "medium":
        return "medium"
    return "low"


def _normalise(text: str) -> str:
    """Collapse whitespace and normalise the punctuation filings use.

    SEC HTML is full of curly quotes, en dashes and non-breaking spaces that
    survive extraction. Comparing raw would report honest quotes as fabricated.
    """
    t = re.sub(r"[\u2018\u2019\u02bc]", "'", text)
    t = re.sub(r"[\u201c\u201d]", '"', t)
    t = re.sub(r"[\u2013\u2014]", "-", t)
    t = re.sub(r"[\u00a0\s]+", " ", t)
    return t.strip().lower()


def verify_quote(quote: str, source: str) -> bool:
    """Is `quote` actually IN `source`?

    Measured on a real MSFT run, of five citations the model returned:

        2  verbatim
        2  STITCHED -- a real passage spliced to other real text, producing a
           sentence that appears nowhere in the filing
        1  invented outright

    Every one carried a valid evidence id, so checking ids alone passed all
    five. An id says which document was consulted; it says nothing about
    whether the sentence attributed to it exists. For a tool whose whole claim
    is traceable evidence, that gap is the important one.

    An unverifiable quote is DROPPED, not repaired. Salvaging the verbatim
    prefix was tempting and wrong, for two reasons:

      * The citation exists to support the conclusion, and the model reasoned
        from the WHOLE quote including the invented part. A prefix may not
        support the claim attached to it, and the model never argued from it.
      * It hides the failure. A report showing nine clean citations reads as if
        the model behaved. "This model composed quotes on this filing" is
        signal a due-diligence tool should surface, not tidy away.
    """
    q, src = _normalise(quote), _normalise(source)
    return bool(q) and q in src


def _cited(raw, by_id: dict[str, EvidenceItem]) -> tuple[list[Evidence], list[str]]:
    """Resolve cited ids AND verify the quotes. Returns (kept, rejected).

    Two gates, because they catch different lies:
      1. the id must name evidence we actually supplied
      2. the quote must actually appear in that evidence

    Measured on a real MSFT run, of five citations the model returned:
        2  verbatim
        2  STITCHED -- a real passage spliced to other real text, producing a
           sentence that appears nowhere in the filing
        1  invented outright

    All five carried valid ids, so checking ids alone passed every one. An id
    says which document was consulted; it says nothing about whether the
    sentence attributed to it exists.

    Rejections are returned, not swallowed. How often a model fabricates on a
    given filing is the most useful reliability signal this tool produces.
    """
    kept: list[Evidence] = []
    rejected: list[str] = []
    for entry in raw or []:
        if not isinstance(entry, dict):
            continue
        cid = str(entry.get("id", "")).strip().upper()
        claimed = str(entry.get("quote") or "")
        item = by_id.get(cid)

        if item is not None and verify_quote(claimed, item.text):
            kept.append(item.to_evidence(claimed))
            continue

        # The quote may be real but attributed to the wrong block. Models mix
        # ids up far more often than they invent text, and dropping a genuine
        # quote over a bookkeeping error loses real evidence. Find its true
        # home and cite THAT, so the report names the section the sentence
        # actually came from.
        source = next((i for i in by_id.values() if verify_quote(claimed, i.text)), None)
        if source is not None:
            log.info("re-attributed a quote from %s to %s", cid or "?", source.id)
            kept.append(source.to_evidence(claimed))
            continue

        why = "no such evidence id" if item is None else "quote appears in no supplied evidence"
        rejected.append(f"{cid or '?'}: {why}")
        log.warning("dropped unverifiable quote on %s: %r", cid or "?", claimed[:80])
    return kept, rejected
