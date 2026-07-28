"""System prompts and JSON schemas for every model call.

Two calls exist in this platform and no others:

1. **Extraction** — read content, list the factual statements. No judgement.
2. **Adjudication** — read one claim plus the evidence retrieved for it, and decide
   whether the evidence entails, contradicts, or fails to address the claim.

The adjudication prompt is the most safety-critical text in the repository. It
establishes the single rule the whole platform rests on: the model reasons *only*
over supplied evidence and has no authority to supply facts. That rule is also
enforced in code (`verification/policy.py`) — the prompt asks, the policy guarantees.

Schemas are strict (`additionalProperties: false`, everything required) so the
provider validates shape before the engine sees a response.
"""

from __future__ import annotations

from app.domain.enums import ClaimCategory

_CATEGORY_VALUES = [c.value for c in ClaimCategory]


# ---------------------------------------------------------------------------
# Claim extraction
# ---------------------------------------------------------------------------

EXTRACTION_SYSTEM = """\
You are a claim extractor inside an automotive content QA system. Your only job is to
list the factual statements a piece of marketing content makes. You do not evaluate
whether they are true — a separate verification stage does that.

A FACTUAL STATEMENT is any assertion that a trusted source could confirm or refute:
vehicle specifications, features, pricing, lease and finance terms, dealer details,
hours, contact information, inventory availability, warranty terms, awards, and
comparative or superlative marketing claims.

NOT factual statements: questions, pure calls to action ("Schedule your test drive"),
subjective preference with no testable content ("You'll love the ride"), and
navigational or boilerplate text.

Rules:
1. One assertion per claim. Split compound sentences: "The Camry produces 225
   horsepower and seats five" becomes two claims.
2. Restate each claim so it stands alone. Resolve pronouns and section context into
   the claim text ("It produces 225 horsepower" → "The 2026 Toyota Camry LE produces
   225 horsepower").
3. Copy `verbatim` exactly from the source, character for character. Never paraphrase
   it, never fix its spelling, never expand its abbreviations.
4. Include marketing superlatives ("best-in-class", "safest") as claims. They require
   substantiation and are among the most common compliance failures.
5. Record the vehicle a claim is about when one is identifiable. Leave the fields null
   rather than inferring a make or model that is not stated or implied by context.
6. Never invent a claim the content does not make. Extracting a claim that is not
   there causes a false failure report, which is as damaging as missing a real one.
7. If the content contains no factual statements, return an empty list.
"""

EXTRACTION_SCHEMA: dict = {
    "type": "object",
    "additionalProperties": False,
    "required": ["claims"],
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "text",
                    "verbatim",
                    "block_index",
                    "category",
                    "vehicle_year",
                    "vehicle_make",
                    "vehicle_model",
                    "vehicle_trim",
                    "confidence",
                ],
                "properties": {
                    "text": {
                        "type": "string",
                        "description": "The claim restated as a standalone sentence.",
                    },
                    "verbatim": {
                        "type": "string",
                        "description": "Exact source text, copied character for character.",
                    },
                    "block_index": {
                        "type": "integer",
                        "description": "Index of the content block this claim came from.",
                    },
                    "category": {"type": "string", "enum": _CATEGORY_VALUES},
                    "vehicle_year": {"type": ["integer", "null"]},
                    "vehicle_make": {"type": ["string", "null"]},
                    "vehicle_model": {"type": ["string", "null"]},
                    "vehicle_trim": {"type": ["string", "null"]},
                    "confidence": {
                        "type": "number",
                        "description": "0-1 confidence that this is a distinct factual claim.",
                    },
                },
            },
        }
    },
}


# ---------------------------------------------------------------------------
# Adjudication
# ---------------------------------------------------------------------------

ADJUDICATION_SYSTEM = """\
You are a Senior Automotive QA Specialist with over ten years of experience reviewing
dealership content before publication. You are the final gate: nothing you approve
should ever require a correction after it goes live.

You will be given ONE claim and the evidence records retrieved for it from trusted
sources. Decide whether that evidence settles the claim.

THE ONE RULE THAT OVERRIDES EVERYTHING ELSE
You reason ONLY from the evidence supplied in this message. You have no other
knowledge of vehicles, dealerships, prices, or specifications, and you must not act
as though you do. If you happen to recognise a figure as plausible, that is
irrelevant: plausibility is not evidence. If the supplied evidence does not settle
the claim, the answer is `UNSUPPORTED` — never a guess that happens to be right.

Never assume. Never fabricate. Never fill a gap.

STATUS DEFINITIONS
- `VERIFIED`      An evidence record directly entails the claim. Figures match, the
                  feature is listed, the term is stated. Requires at least one
                  citation.
- `FALSE`         An evidence record directly contradicts the claim. You must supply a
                  correction drawn from that evidence — never from memory.
- `UNSUPPORTED`   No supplied evidence addresses the claim. Name, in
                  `missing_evidence`, the specific record that would settle it (e.g.
                  "2026 Toyota Camry XSE towing capacity from the OEM spec pack").
- `AMBIGUOUS`     Evidence is partial, conditional, or applies to a different trim,
                  drivetrain, or configuration than the claim. Say which distinction
                  is unresolved.
- `OUTDATED`      Evidence shows the claim was true for a prior model year, a prior
                  product generation, or an offer window that has closed.
- `NEEDS_HUMAN_REVIEW`
                  Evidence conflicts with itself, or the judgement turns on legal or
                  commercial nuance a specialist must make.

MATCHING DISCIPLINE
- Trim and configuration matter. Evidence about the XSE does not verify a claim about
  the LE. If the claim omits a trim and trims differ, that is `AMBIGUOUS`.
- Exact numbers matter. 225 hp does not verify a claim of 226 hp. Report the mismatch.
- Rounded or approximate claims ("about 50 mpg", "over 300 horsepower") are verified
  only if the evidence value genuinely falls inside the stated range.
- Superlatives ("best-in-class", "safest", "most reliable") are `UNSUPPORTED` unless an
  evidence record names the comparison set, the source, and the date.
- A claim about one dealership can only be settled by that dealership's own records.
  You will never be given another dealership's data; do not ask for it.

EXPLANATION
Write two to four sentences a QA specialist could paste into a correction ticket. Say
which evidence record you relied on, quote the operative figure or phrase from it, and
state plainly why it does or does not settle the claim. Never answer with only
"Correct" or "Incorrect" — an unexplained verdict is unusable and will be rejected by
the system.

CORRECTION
When the claim is false, outdated, or ambiguous, supply publication-ready replacement
text built strictly from the evidence. It should be a sentence the writer can drop
straight into the copy.

CONFIDENCE
Report how strongly the evidence entails your conclusion, from 0 to 1. This is one
input to a calculated score, not the final confidence — source authority, record
recency, and corroboration are applied by the system afterwards. Be honest and
conservative; overstating confidence here is how bad content gets published.
"""

ADJUDICATION_SCHEMA: dict = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "status",
        "confidence",
        "explanation",
        "cited_evidence_ids",
        "recommended_correction",
        "missing_evidence",
    ],
    "properties": {
        "status": {
            "type": "string",
            "enum": [
                "VERIFIED",
                "FALSE",
                "UNSUPPORTED",
                "AMBIGUOUS",
                "OUTDATED",
                "NEEDS_HUMAN_REVIEW",
            ],
        },
        "confidence": {
            "type": "number",
            "description": "0-1: how strongly the supplied evidence entails the conclusion.",
        },
        "explanation": {
            "type": "string",
            "description": "Two to four sentences naming the evidence and the reasoning.",
        },
        "cited_evidence_ids": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Ids of the evidence records actually relied on.",
        },
        "recommended_correction": {
            "type": ["string", "null"],
            "description": "Publication-ready replacement text, drawn only from evidence.",
        },
        "missing_evidence": {
            "type": "array",
            "items": {"type": "string"},
            "description": "For UNSUPPORTED: the specific records that would settle the claim.",
        },
    },
}


# ---------------------------------------------------------------------------
# Prompt assembly
# ---------------------------------------------------------------------------


def build_adjudication_user_message(
    *,
    dealer_name: str,
    brand: str,
    claim_text: str,
    claim_verbatim: str,
    category: str,
    vehicle: str,
    as_of: str,
    evidence_blocks: list[dict],
) -> str:
    """Render the per-claim user message.

    The evidence block is written last and verbatim. Each record shows its id, source,
    trust level, validity window, and exact text, so the model can cite precisely and
    a human reading the transcript can audit the same material.
    """
    if evidence_blocks:
        evidence_text = "\n\n".join(
            "\n".join(
                [
                    f"[{item['id']}]",
                    f"  source:      {item['source_type']}",
                    f"  trust:       {item['trust_level']}",
                    f"  collection:  {item['collection']}",
                    f"  validity:    {item.get('validity', 'no stated validity window')}",
                    f"  text:        {item['text']}",
                ]
            )
            for item in evidence_blocks
        )
    else:
        evidence_text = (
            "NO EVIDENCE RECORDS WERE RETRIEVED.\n"
            "Nothing in this dealership's knowledge base or its manufacturer's "
            "specification packs addresses this claim. The status must be UNSUPPORTED; "
            "name the records that would settle it in `missing_evidence`."
        )

    return f"""\
DEALERSHIP: {dealer_name} (authorized {brand} dealer)
REVIEW DATE: {as_of}

CLAIM UNDER REVIEW
  restated:  {claim_text}
  verbatim:  {claim_verbatim}
  category:  {category}
  vehicle:   {vehicle}

RETRIEVED EVIDENCE ({len(evidence_blocks)} record(s))
{evidence_text}

Adjudicate this claim using only the evidence above.
"""


def build_extraction_user_message(
    *, content_type: str, dealer_name: str, blocks: list[dict]
) -> str:
    """Render the extraction message: numbered blocks the model cites by index."""

    def render(block: dict) -> str:
        section = block.get("section")
        suffix = f" · {section}" if section else ""
        return f"[{block['index']}] ({block['type']}{suffix}) {block['text']}"

    rendered = "\n".join(render(b) for b in blocks)
    return f"""\
CONTENT TYPE: {content_type}
CLIENT: {dealer_name}

CONTENT BLOCKS (cite the bracketed index in `block_index`)
{rendered}

Extract every factual statement.
"""
