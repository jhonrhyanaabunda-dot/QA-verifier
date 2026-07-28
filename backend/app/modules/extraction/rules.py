"""Rule-based claim extraction.

Splits a normalized document into candidate factual statements without calling a
language model. This path is the engine's floor: it is deterministic, free, instant,
and always available, so the platform degrades to "slightly coarser claims" rather
than "no verification" when the LLM is unreachable.

It is deliberately biased toward recall on *checkable* statements and toward
rejection of everything else. A missed claim is an unverified sentence in published
content; a spurious claim is a reviewer's wasted minute. Both matter, but the first
is the failure this system exists to prevent — so ambiguous sentences that carry a
number, a spec keyword, a dealer fact, or a superlative are kept.
"""

from __future__ import annotations

import re
from typing import Iterator, Optional

from app.domain.enums import BlockType
from app.domain.models import (
    Claim,
    ContentBlock,
    NormalizedDocument,
    NumericAssertion,
    VehicleReference,
)
from app.domain.text import (
    AWARD_PATTERNS,
    COMPARISON_PATTERNS,
    VehicleVocabulary,
    extract_numeric_assertions,
    find_superlatives,
    split_sentences,
)
from app.modules.extraction.classifier import classify

# --- Signals that a sentence asserts something checkable ---------------------

_SPEC_KEYWORDS = re.compile(
    r"\b(?:horsepower|hp|torque|lb-?ft|mpg|mpge|engine|transmission|cvt|drivetrain|awd|fwd|rwd|"
    r"4wd|xdrive|4matic|htrac|tow(?:ing)?|payload|cargo|wheelbase|seating|seats|trim|package|"
    r"warrant(?:y|ies)|msrp|apr|lease|financ\w*|safety|airbag|eyesight|pro ?pilot|safety sense|"
    r"safety shield|co-?pilot ?360|smartsense|carplay|android auto|infotainment|touchscreen|"
    r"hybrid|electric|battery|range|standard|available|equipped|includes?|features?|offers?|"
    r"comes with|epa)\b",
    re.I,
)

_DEALER_KEYWORDS = re.compile(
    r"\b(?:dealership|showroom|service (?:center|department)|parts department|finance department|"
    r"sales team|open|closed|hours|located|address|call|phone|in stock|inventory|test drive|"
    r"appointment|serving|family[- ]owned)\b",
    re.I,
)

_HAS_DIGIT = re.compile(r"\d")

# --- Signals that a sentence asserts nothing (and must not become a claim) ---

_QUESTION = re.compile(r"\?\s*$")

_PURE_CTA = re.compile(
    r"^(?:click|call|visit|stop by|come (?:in|see)|contact|schedule|browse|explore|shop|"
    r"apply|get|find|discover|learn more|see|check out|request|start)\b",
    re.I,
)

_SUBJECTIVE_OPENER = re.compile(
    r"^(?:we (?:think|believe|know|love)|you'?ll (?:love|enjoy|find)|imagine|picture|"
    r"whether you|if you'?re|there'?s nothing like|let'?s)\b",
    re.I,
)

_BOILERPLATE = re.compile(
    r"^(?:copyright|all rights reserved|privacy policy|terms of use|cookie|share this|"
    r"posted (?:on|by)|written by|read more|tags?:|categor(?:y|ies):)",
    re.I,
)

#: A sentence shorter than this cannot carry a verifiable proposition.
_MIN_WORDS = 4


class RuleBasedExtractor:
    """Deterministic sentence-level claim extraction."""

    def __init__(self, *, min_words: int = _MIN_WORDS) -> None:
        self._min_words = min_words

    def extract(
        self,
        document: NormalizedDocument,
        *,
        vocabulary: Optional[VehicleVocabulary] = None,
    ) -> list[Claim]:
        claims: list[Claim] = []
        inherited_vehicle: Optional[dict] = None
        context_level = 0

        for block in document.blocks:
            if block.type is BlockType.CODE:
                continue

            # A heading naming a vehicle sets the subject for everything beneath it,
            # so "It produces 201 horsepower" under "2026 Aurora Vertex › Performance"
            # resolves. A sub-heading inherits that subject; a heading at the same or a
            # higher level *clears* it, so content under "A Note on the Previous
            # Generation" is not silently attributed to the car discussed three
            # sections earlier and checked against its specifications.
            if block.type is BlockType.HEADING:
                level = block.level or 1
                heading_vehicle = self._extract_vehicle(block.text, vocabulary)
                if heading_vehicle:
                    inherited_vehicle = heading_vehicle
                    context_level = level
                elif level <= context_level:
                    inherited_vehicle = None
                    context_level = 0
                continue

            for sentence in self._candidate_sentences(block):
                sentence_vehicle = self._extract_vehicle(sentence, vocabulary)
                if sentence_vehicle:
                    # An explicit mention re-anchors the subject for the sentences
                    # that follow it, which is how prose actually reads.
                    inherited_vehicle = sentence_vehicle

                claim = self._build_claim(
                    sentence=sentence,
                    block=block,
                    document=document,
                    sentence_vehicle=sentence_vehicle,
                    inherited_vehicle=inherited_vehicle,
                    vocabulary=vocabulary,
                )
                if claim is not None:
                    claims.append(claim)

        return claims

    @staticmethod
    def _extract_vehicle(
        text: str, vocabulary: Optional[VehicleVocabulary]
    ) -> Optional[dict]:
        from app.domain.text import DEFAULT_VOCABULARY

        return (vocabulary or DEFAULT_VOCABULARY).extract(text)

    # -- candidate selection ----------------------------------------------

    def _candidate_sentences(self, block: ContentBlock) -> Iterator[str]:
        # Table rows and list items are already atomic; splitting them on periods
        # would shred "5.7L V8 | 400 hp" into nonsense.
        if block.type in (BlockType.TABLE_ROW, BlockType.LIST_ITEM):
            yield block.text
            return
        for sentence in split_sentences(block.text):
            yield sentence

    def _is_factual(self, sentence: str) -> bool:
        """Whether a sentence asserts something a trusted source could settle."""
        stripped = sentence.strip()
        if len(stripped.split()) < self._min_words:
            return False
        if _QUESTION.search(stripped):
            return False
        if _BOILERPLATE.match(stripped):
            return False
        if _SUBJECTIVE_OPENER.match(stripped):
            return False

        has_evidence_hook = bool(
            _HAS_DIGIT.search(stripped)
            or _SPEC_KEYWORDS.search(stripped)
            or _DEALER_KEYWORDS.search(stripped)
            or find_superlatives(stripped)
            or any(p.search(stripped) for p in COMPARISON_PATTERNS)
            or any(p.search(stripped) for p in AWARD_PATTERNS)
        )
        if not has_evidence_hook:
            return False

        # A pure call to action is only a claim if it also asserts a fact
        # ("Call us at (555) 555-0100" asserts a phone number; "Call us today" does not).
        if _PURE_CTA.match(stripped) and not _HAS_DIGIT.search(stripped):
            return False

        return True

    # -- claim construction -------------------------------------------------

    def _build_claim(
        self,
        *,
        sentence: str,
        block: ContentBlock,
        document: NormalizedDocument,
        sentence_vehicle: Optional[dict],
        inherited_vehicle: Optional[dict],
        vocabulary: Optional[VehicleVocabulary],
    ) -> Optional[Claim]:
        if not self._is_factual(sentence):
            return None

        numerics = [
            NumericAssertion(attribute=attribute, value=value, unit=unit, raw=raw)
            for attribute, value, unit, raw in extract_numeric_assertions(sentence)
        ]

        vehicle_data = sentence_vehicle
        resolved_from_context = False
        if vehicle_data is None and inherited_vehicle is not None:
            vehicle_data = inherited_vehicle
            resolved_from_context = True

        # A trim named in this sentence overrides one inherited from context: "Step up
        # to the Sport" changes which column of the spec sheet applies.
        if vehicle_data is not None and resolved_from_context:
            explicit_trim = self._trim_in_sentence(sentence, vehicle_data, vocabulary)
            if explicit_trim:
                vehicle_data = {**vehicle_data, "trim": explicit_trim}

        vehicle = VehicleReference(**vehicle_data) if vehicle_data else None
        category = classify(sentence, numerics, has_vehicle=vehicle is not None)

        # Restate the claim standalone so it is readable out of context in a report.
        standalone = self._restate(sentence, vehicle, resolved_from_context)

        return Claim(
            document_id=document.id,
            text=standalone,
            verbatim=sentence.strip(),
            block_index=block.index,
            locator=self._locator(block),
            category=category,
            vehicle=vehicle,
            numerics=numerics,
            extraction_method="rule",
            extraction_confidence=0.9 if numerics else 0.75,
        )

    @staticmethod
    def _trim_in_sentence(
        sentence: str, vehicle_data: dict, vocabulary: Optional[VehicleVocabulary]
    ) -> Optional[str]:
        if vocabulary is None:
            return None
        model = str(vehicle_data.get("model") or "")
        return vocabulary.find_trim(sentence, model) if model else None

    @staticmethod
    def _restate(
        sentence: str, vehicle: Optional[VehicleReference], resolved_from_context: bool
    ) -> str:
        """Prefix a context-resolved pronoun subject with the vehicle it refers to."""
        sentence = sentence.strip()
        if not (resolved_from_context and vehicle and vehicle.is_resolvable):
            return sentence
        if re.match(r"^(?:it|this|that|they|these|the vehicle|the car)\b", sentence, re.I):
            return f"[{vehicle.key}] {sentence}"
        return sentence

    @staticmethod
    def _locator(block: ContentBlock) -> str:
        trail = " › ".join(block.section_path)
        return f"{trail} › {block.human_locator}" if trail else block.human_locator
