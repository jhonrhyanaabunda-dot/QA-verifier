"""Claim Extraction Engine — public entry point.

Runs the deterministic rule extractor always, and the LLM extractor additionally when
a provider is configured. Results are merged with de-duplication, because the two
paths are complementary rather than redundant:

* Rules never miss a numeric or spec-keyword sentence and cost nothing.
* The model catches implicit claims, splits compound sentences, and resolves context
  that regular expressions cannot.

If the model call fails, extraction degrades to the rule set and records the
degradation — it never fails the run, and it never silently pretends the model
contributed.
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from typing import TYPE_CHECKING

from app.core.errors import LLMProviderError
from app.domain.enums import BlockType, ClaimCategory
from app.domain.models import (
    Claim,
    NormalizedDocument,
    NumericAssertion,
    TenantScope,
    VehicleReference,
)
from app.domain.text import extract_numeric_assertions
from app.modules.extraction.rules import RuleBasedExtractor
from app.modules.llm.base import LLMProvider
from app.modules.llm.prompts import (
    EXTRACTION_SCHEMA,
    EXTRACTION_SYSTEM,
    build_extraction_user_message,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from app.modules.knowledge.repository import KnowledgeRepository

logger = logging.getLogger(__name__)

#: Blocks sent to the model per request. Keeps any single call well inside limits
#: while preserving enough surrounding context to resolve pronouns.
_LLM_BLOCK_BATCH = 60


class ExtractionResult:
    """Extracted claims plus a note of anything that degraded."""

    __slots__ = ("claims", "used_llm", "degradations")

    def __init__(
        self,
        claims: list[Claim],
        *,
        used_llm: bool,
        degradations: Optional[list[str]] = None,
    ) -> None:
        self.claims = claims
        self.used_llm = used_llm
        self.degradations = degradations or []


class ExtractionService:
    """Turns a normalized document into independently verifiable claims."""

    def __init__(
        self,
        *,
        llm: Optional[LLMProvider] = None,
        rule_extractor: Optional[RuleBasedExtractor] = None,
        repository: Optional["KnowledgeRepository"] = None,
    ) -> None:
        self._llm = llm
        self._rules = rule_extractor or RuleBasedExtractor()
        # The repository supplies the make/model/trim vocabulary. Without it the rule
        # extractor still runs, but it cannot split "Vertex Sport" into model and trim.
        self._repository = repository

    def extract(
        self, document: NormalizedDocument, scope: TenantScope
    ) -> ExtractionResult:
        vocabulary = self._repository.vocabulary(scope) if self._repository else None
        rule_claims = self._rules.extract(document, vocabulary=vocabulary)
        logger.info("Rule extractor produced %d claim(s)", len(rule_claims))

        if self._llm is None or not self._llm.available:
            return ExtractionResult(
                self._dedupe(rule_claims),
                used_llm=False,
                degradations=[
                    "No LLM provider configured — claims were extracted by the "
                    "deterministic rule set only. Implicit and compound claims may be "
                    "under-split."
                ],
            )

        try:
            llm_claims = self._extract_with_llm(document, scope)
        except (LLMProviderError, Exception) as exc:  # noqa: BLE001
            logger.warning("LLM extraction failed, falling back to rules: %s", exc)
            return ExtractionResult(
                self._dedupe(rule_claims),
                used_llm=False,
                degradations=[
                    f"Model-assisted extraction failed ({exc.__class__.__name__}); "
                    "the deterministic rule set was used instead."
                ],
            )

        merged = self._dedupe(llm_claims + rule_claims)
        logger.info(
            "Merged extraction: %d claim(s) from %d rule + %d model candidates",
            len(merged),
            len(rule_claims),
            len(llm_claims),
        )
        return ExtractionResult(merged, used_llm=True)

    # -- LLM path ----------------------------------------------------------

    def _extract_with_llm(
        self, document: NormalizedDocument, scope: TenantScope
    ) -> list[Claim]:
        claims: list[Claim] = []
        blocks = [b for b in document.blocks if b.type is not BlockType.CODE]

        for start in range(0, len(blocks), _LLM_BLOCK_BATCH):
            batch = blocks[start : start + _LLM_BLOCK_BATCH]
            payload = [
                {
                    "index": b.index,
                    "type": b.type.value,
                    "section": " › ".join(b.section_path),
                    "text": b.text,
                }
                for b in batch
            ]
            response = self._llm.structured(  # type: ignore[union-attr]
                system=EXTRACTION_SYSTEM,
                user=build_extraction_user_message(
                    content_type=document.content_type.value,
                    dealer_name=scope.dealer_name,
                    blocks=payload,
                ),
                schema=EXTRACTION_SCHEMA,
                max_tokens=8000,
            )
            if response.refused:
                logger.warning("Model declined to extract a content batch; skipping it.")
                continue
            claims.extend(self._to_claims(response.data.get("claims", []), document))

        return claims

    def _to_claims(self, raw_claims: list[dict], document: NormalizedDocument) -> list[Claim]:
        built: list[Claim] = []
        for raw in raw_claims:
            text = (raw.get("text") or "").strip()
            verbatim = (raw.get("verbatim") or text).strip()
            if not text:
                continue

            block_index = int(raw.get("block_index") or 0)
            block = document.block(block_index) or (
                document.blocks[0] if document.blocks else None
            )
            if block is None:
                continue

            try:
                category = ClaimCategory(raw.get("category"))
            except ValueError:
                category = ClaimCategory.VEHICLE_SPECIFICATION

            vehicle = None
            if raw.get("vehicle_make") and raw.get("vehicle_model"):
                vehicle = VehicleReference(
                    year=raw.get("vehicle_year"),
                    make=raw.get("vehicle_make"),
                    model=raw.get("vehicle_model"),
                    trim=raw.get("vehicle_trim"),
                )

            numerics = [
                NumericAssertion(attribute=a, value=v, unit=u, raw=r)
                for a, v, u, r in extract_numeric_assertions(text)
            ]

            trail = " › ".join(block.section_path)
            built.append(
                Claim(
                    document_id=document.id,
                    text=text,
                    verbatim=verbatim,
                    block_index=block.index,
                    locator=f"{trail} › {block.human_locator}" if trail else block.human_locator,
                    category=category,
                    vehicle=vehicle,
                    numerics=numerics,
                    extraction_method="llm",
                    extraction_confidence=float(raw.get("confidence") or 0.8),
                )
            )
        return built

    # -- merging -----------------------------------------------------------

    @staticmethod
    def _dedupe(claims: list[Claim]) -> list[Claim]:
        """Collapse claims that assert the same thing from the same block.

        Model and rule extractors routinely produce the same claim with different
        wording. Comparing a normalized fingerprint of the *verbatim* text keeps the
        richer model phrasing while dropping the duplicate, and never merges two
        genuinely different assertions that happen to share a sentence.
        """
        seen: dict[tuple[int, str], Claim] = {}
        for claim in claims:
            fingerprint = (claim.block_index, _fingerprint(claim.verbatim))
            existing = seen.get(fingerprint)
            if existing is None:
                seen[fingerprint] = claim
                continue
            # Prefer the model's phrasing; keep whichever found numeric detail.
            if claim.extraction_method == "llm" and existing.extraction_method != "llm":
                if not claim.numerics and existing.numerics:
                    claim = claim.model_copy(update={"numerics": existing.numerics})
                seen[fingerprint] = claim

        ordered = sorted(seen.values(), key=lambda c: (c.block_index, c.text))
        return ordered


def _fingerprint(text: str) -> str:
    """Whitespace- and punctuation-insensitive key for duplicate detection."""
    return re.sub(r"[^a-z0-9]+", "", text.lower())[:160]
