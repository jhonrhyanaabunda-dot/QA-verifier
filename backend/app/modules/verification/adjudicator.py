"""Adjudicators — proposing an outcome from claim + evidence.

Two implementations, used together:

* `DeterministicAdjudicator` compares structured facts. When a claim asserts "225
  horsepower" and a spec record holds `horsepower = 225 hp`, no language model is
  needed or wanted: the comparison is exact, instant, free, and cannot hallucinate.
  It also handles feature-list membership, superlative substantiation, and colour /
  trim / package existence.
* `LLMAdjudicator` handles everything the deterministic path declines — prose claims,
  conditional phrasing, trim-scope questions — by asking Claude to reason strictly
  over the same evidence.

Both return an `AdjudicationProposal`. Neither produces a `Verdict` directly; the
policy gates do that. An adjudicator can propose `VERIFIED` all day and the policy will
still refuse it without qualifying evidence.
"""

from __future__ import annotations

import logging
import re
from datetime import date
from typing import Optional, Protocol, Sequence

from app.core.errors import AdjudicationError, LLMProviderError
from app.domain.enums import ClaimCategory, ClaimFamily, VerificationStatus
from app.domain.models import Claim, Evidence, TenantScope
from app.domain.text import find_superlatives
from app.modules.llm.base import LLMProvider
from app.modules.llm.prompts import (
    ADJUDICATION_SCHEMA,
    ADJUDICATION_SYSTEM,
    build_adjudication_user_message,
)
from app.modules.verification.policy import AdjudicationProposal

logger = logging.getLogger(__name__)

#: Relative tolerance when comparing asserted figures to spec values.
#: Zero for regulated figures — an EPA number is the number, not approximately it.
_TOLERANCE: dict[str, float] = {
    "horsepower": 0.0,
    "torque": 0.0,
    "fuel_economy": 0.0,
    "fuel_economy_city": 0.0,
    "fuel_economy_highway": 0.0,
    "fuel_economy_combined": 0.0,
    "towing_capacity": 0.0,
    "seating_capacity": 0.0,
    "price": 0.0,
    "apr": 0.0,
    "cargo_capacity": 0.02,  # published to one decimal; allow rounding
    "wheelbase": 0.01,
    "curb_weight": 0.01,
}

#: Claim attributes that a generic evidence attribute may satisfy.
_ATTRIBUTE_ALIASES: dict[str, set[str]] = {
    "fuel_economy": {
        "fuel_economy_city",
        "fuel_economy_highway",
        "fuel_economy_combined",
    },
}

_APPROXIMATOR = re.compile(
    r"\b(?:about|around|roughly|approximately|nearly|almost|up to|over|more than|"
    r"under|less than|starting at|as (?:much|little) as)\b",
    re.I,
)


class Adjudicator(Protocol):
    def adjudicate(
        self,
        *,
        claim: Claim,
        evidence: Sequence[Evidence],
        scope: TenantScope,
        as_of: date,
    ) -> Optional[AdjudicationProposal]:
        """Return a proposal, or `None` to decline and defer to the next adjudicator."""
        ...


# ---------------------------------------------------------------------------
# Deterministic
# ---------------------------------------------------------------------------


class DeterministicAdjudicator:
    """Structured comparison. Declines anything it cannot decide exactly."""

    name = "deterministic"

    def adjudicate(
        self,
        *,
        claim: Claim,
        evidence: Sequence[Evidence],
        scope: TenantScope,
        as_of: date,
    ) -> Optional[AdjudicationProposal]:
        if not evidence:
            return AdjudicationProposal(
                status=VerificationStatus.UNSUPPORTED,
                confidence=0.0,
                explanation="",  # policy writes the canonical no-evidence explanation
                adjudicator=self.name,
            )

        numeric = self._adjudicate_numeric(claim, evidence)
        if numeric is not None:
            return numeric

        superlative = self._adjudicate_superlative(claim, evidence)
        if superlative is not None:
            return superlative

        feature = self._adjudicate_feature(claim, evidence)
        if feature is not None:
            return feature

        exact = self._adjudicate_exact_value(claim, evidence)
        if exact is not None:
            return exact

        return None  # defer to the LLM adjudicator

    # -- numeric -----------------------------------------------------------

    def _adjudicate_numeric(
        self, claim: Claim, evidence: Sequence[Evidence]
    ) -> Optional[AdjudicationProposal]:
        if not claim.numerics:
            return None

        approximate = bool(_APPROXIMATOR.search(claim.verbatim))

        claim_trim = (claim.vehicle.trim if claim.vehicle else None) or None

        # Evidence about a different model year cannot settle this claim. Comparing a
        # 2024 figure against a 2026 spec sheet and reporting FALSE would be the
        # engine inventing an error, which is exactly what it exists to prevent.
        in_year = self._same_model_year(claim, evidence)
        if not in_year and any(
            e.vehicle_key for e in evidence
        ) and claim.vehicle and claim.vehicle.year:
            return AdjudicationProposal(
                status=VerificationStatus.UNSUPPORTED,
                confidence=0.0,
                explanation=(
                    f"The claim describes a {claim.vehicle.year} vehicle, but the only "
                    "specification records in scope are for a different model year. "
                    "Specifications change between model years, so those records cannot "
                    "settle this claim in either direction."
                ),
                missing_evidence=[
                    f"Official specification pack for the {claim.vehicle.year} "
                    f"{claim.vehicle.make} {claim.vehicle.model}."
                ],
                adjudicator=self.name,
            )

        for assertion in claim.numerics:
            matches = self._matching_evidence(
                assertion.attribute, assertion.unit, in_year or evidence
            )
            if not matches:
                continue

            # When the claim names a trim, only that trim's record can settle it.
            # Comparing an LE claim against XSE figures is the single most common way
            # an automotive spec check goes wrong.
            if claim_trim:
                scoped = [
                    (item, value)
                    for item, value in matches
                    if str((item.attributes or {}).get("trim", "")).lower()
                    == claim_trim.lower()
                ]
                if scoped:
                    matches = scoped

            exact: list[tuple[Evidence, float]] = []
            conflicting: list[tuple[Evidence, float]] = []
            for item, value in matches:
                tolerance = _TOLERANCE.get(assertion.attribute, 0.01)
                allowed = max(abs(value), abs(assertion.value)) * tolerance
                if abs(value - assertion.value) <= allowed:
                    exact.append((item, value))
                else:
                    conflicting.append((item, value))

            if exact:
                item, value = exact[0]
                trim = (item.attributes or {}).get("trim")
                scope_note = (
                    f" This figure is for the {trim} trim."
                    if trim and not (claim.vehicle and claim.vehicle.trim)
                    else ""
                )
                status = VerificationStatus.VERIFIED
                explanation = (
                    f"The claim states {assertion.raw}. Trusted source '{item.title}' records "
                    f"{assertion.attribute.replace('_', ' ')} as {value}"
                    f"{' ' + (assertion.unit or '')}, an exact match.{scope_note}"
                )
                # Same attribute, different values across trims, and the claim did not
                # say which trim it means: the reader cannot tell which figure applies.
                if conflicting and not (claim.vehicle and claim.vehicle.trim):
                    others = ", ".join(
                        f"{v} ({(e.attributes or {}).get('trim', 'unspecified trim')})"
                        for e, v in conflicting[:3]
                    )
                    status = VerificationStatus.AMBIGUOUS
                    explanation += (
                        f" However, other trims record different values ({others}), and the "
                        "claim does not state which trim it describes. State the trim so the "
                        "figure is unambiguous."
                    )
                return AdjudicationProposal(
                    status=status,
                    confidence=0.95 if status is VerificationStatus.VERIFIED else 0.6,
                    explanation=explanation,
                    cited_evidence_ids=[item.record_id],
                    adjudicator=self.name,
                    recommended_correction=(
                        None
                        if status is VerificationStatus.VERIFIED
                        else f"State the trim, e.g. \"the {trim} produces {value} "
                        f"{assertion.unit or ''}\".".replace("  ", " ")
                    ),
                )

            if conflicting:
                if approximate and self._within_approximation(assertion.value, conflicting):
                    item, value = conflicting[0]
                    return AdjudicationProposal(
                        status=VerificationStatus.VERIFIED,
                        confidence=0.8,
                        explanation=(
                            f"The claim states {assertion.raw} using approximate language. "
                            f"Trusted source '{item.title}' records {value}"
                            f"{' ' + (assertion.unit or '')}, which the approximation covers."
                        ),
                        cited_evidence_ids=[item.record_id],
                        adjudicator=self.name,
                    )

                item, value = conflicting[0]
                trim = (item.attributes or {}).get("trim")
                trim_text = f" {trim}" if trim else ""
                subject = _subject_phrase(claim, trim)
                label = assertion.attribute.replace("_", " ")
                unit_text = f" {assertion.unit}" if assertion.unit else ""

                # Only call a claim FALSE when we are confident the evidence describes
                # the same thing. If the claim never named a vehicle and the evidence
                # is trim-specific, the mismatch may just be the wrong comparison —
                # report it as AMBIGUOUS so a reviewer decides, rather than asserting
                # an error the engine cannot actually prove.
                unanchored = claim.vehicle is None and bool(trim)
                if unanchored:
                    return AdjudicationProposal(
                        status=VerificationStatus.AMBIGUOUS,
                        confidence=0.55,
                        explanation=(
                            f"The claim states {assertion.raw} but does not say which vehicle "
                            f"or trim it describes. The closest trusted record, '{item.title}', "
                            f"gives {label} as {value}{unit_text} for the {trim} trim, which "
                            "does not match. Without a stated subject the engine cannot tell "
                            "whether the figure is wrong or simply about something else."
                        ),
                        cited_evidence_ids=[item.record_id],
                        recommended_correction=(
                            f"State the model year, model and trim this figure applies to, "
                            f"for example \"the {item.attributes.get('trim', '')} has a {label} "
                            f"of {value}{unit_text}\"."
                        ),
                        adjudicator=self.name,
                    )

                return AdjudicationProposal(
                    status=VerificationStatus.FALSE,
                    confidence=0.95,
                    explanation=(
                        f"The claim states {assertion.raw}, but trusted source '{item.title}' "
                        f"records {label} as {value}{unit_text} for the"
                        f"{trim_text or ' specified'} configuration. The figures do not agree, "
                        "so the claim as written is incorrect."
                    ),
                    cited_evidence_ids=[item.record_id],
                    recommended_correction=(
                        f"Change the figure to match the specification: {subject} has a "
                        f"{label} of {value}{unit_text}."
                    ),
                    adjudicator=self.name,
                )

        return None

    @staticmethod
    def _same_model_year(claim: Claim, evidence: Sequence[Evidence]) -> list[Evidence]:
        """Evidence whose model year matches the claim's, or all of it if unknowable."""
        year = claim.vehicle.year if claim.vehicle else None
        if year is None:
            return list(evidence)
        matched = [
            e for e in evidence if not e.vehicle_key or str(year) in e.vehicle_key
        ]
        return matched

    @staticmethod
    def _matching_evidence(
        attribute: str, unit: Optional[str], evidence: Sequence[Evidence]
    ) -> list[tuple[Evidence, float]]:
        """Evidence records holding a comparable value for this attribute."""
        acceptable = {attribute} | _ATTRIBUTE_ALIASES.get(attribute, set())
        matches: list[tuple[Evidence, float]] = []
        for item in evidence:
            attributes = item.attributes or {}
            if attributes.get("attribute") not in acceptable:
                continue
            raw_value = attributes.get("value")
            if not isinstance(raw_value, (int, float)):
                continue
            evidence_unit = attributes.get("unit")
            if unit and evidence_unit and str(evidence_unit).lower() != unit.lower():
                continue
            matches.append((item, float(raw_value)))
        return matches

    @staticmethod
    def _within_approximation(
        asserted: float, conflicting: Sequence[tuple[Evidence, float]]
    ) -> bool:
        """Whether hedged phrasing ("about 50 mpg") genuinely covers the real value."""
        return any(abs(value - asserted) / max(abs(value), 1.0) <= 0.05 for _, value in conflicting)

    # -- superlatives ------------------------------------------------------

    def _adjudicate_superlative(
        self, claim: Claim, evidence: Sequence[Evidence]
    ) -> Optional[AdjudicationProposal]:
        superlatives = find_superlatives(claim.verbatim)
        if not superlatives:
            return None

        phrases = ", ".join(f'"{verbatim}"' for _, verbatim in superlatives)
        award_records = [e for e in evidence if e.collection in ("oem.awards", "client.approved_language")]

        for record in award_records:
            haystack = record.excerpt.lower()
            if any(verbatim.lower() in haystack for _, verbatim in superlatives):
                return AdjudicationProposal(
                    status=VerificationStatus.VERIFIED,
                    confidence=0.85,
                    explanation=(
                        f"The superlative {phrases} appears verbatim in trusted source "
                        f"'{record.title}', which is an approved, published claim for this "
                        "client or manufacturer."
                    ),
                    cited_evidence_ids=[record.record_id],
                    adjudicator=self.name,
                )

        return AdjudicationProposal(
            status=VerificationStatus.UNSUPPORTED,
            confidence=0.0,
            explanation=(
                f"The statement makes an absolute superlative claim ({phrases}). No trusted "
                "source in scope names a comparison set, a measurement, a third-party study, "
                "or a publication date that would substantiate it. Under FTC advertising "
                "guidance an unqualified superlative requires substantiation at the time of "
                "publication."
            ),
            missing_evidence=[
                "A dated third-party study or OEM award record naming the comparison set "
                f"that substantiates {phrases}.",
                "Alternatively, client-approved marketing language authorising this phrase.",
            ],
            recommended_correction=(
                "Either cite the source, segment and date in the same sentence (for example "
                '"best-in-class cargo space among 2026 compact SUVs, per EPA interior volume '
                'as of July 2026"), or replace the superlative with a specific, verifiable '
                "figure from the specification."
            ),
            adjudicator=self.name,
        )

    # -- feature membership -------------------------------------------------

    def _adjudicate_feature(
        self, claim: Claim, evidence: Sequence[Evidence]
    ) -> Optional[AdjudicationProposal]:
        """Decide list-membership claims: features, colours, packages, trims."""
        if claim.category.family is not ClaimFamily.VEHICLE:
            return None

        list_records = [e for e in evidence if isinstance((e.attributes or {}).get("values"), list)]
        if not list_records:
            return None

        haystack = claim.verbatim.lower()
        for record in list_records:
            values = [str(v) for v in (record.attributes or {}).get("values", [])]
            for value in values:
                if len(value) < 4:
                    continue
                if value.lower() in haystack:
                    field = (record.attributes or {}).get("field", "feature list")
                    trim = (record.attributes or {}).get("trim")
                    trim_text = f" on the {trim} trim" if trim else ""
                    return AdjudicationProposal(
                        status=VerificationStatus.VERIFIED,
                        confidence=0.88,
                        explanation=(
                            f'The claim references "{value}". Trusted source "{record.title}" '
                            f"lists it under {str(field).replace('_', ' ')}{trim_text}, which "
                            "confirms the reference."
                        ),
                        cited_evidence_ids=[record.record_id],
                        adjudicator=self.name,
                    )
        return None

    # -- exact scalar values ------------------------------------------------

    #: Evidence attributes whose value is a single string the claim can quote back:
    #: dealer contact details and non-numeric specifications.
    _SCALAR_ATTRIBUTES = (
        "phone",
        "street",
        "city",
        "postal_code",
        "engine",
        "transmission",
        "website",
        "name",
    )

    def _adjudicate_exact_value(
        self, claim: Claim, evidence: Sequence[Evidence]
    ) -> Optional[AdjudicationProposal]:
        """Verify a claim that quotes a stored value verbatim.

        Dealer facts and non-numeric specifications are settled by exact containment:
        if the knowledge base says the sales line is "(555) 555-0101" and the copy
        contains that exact string, the claim is verified — no model judgement is
        needed or wanted for a string comparison.
        """
        haystack = claim.verbatim.lower()

        for item in evidence:
            attributes = item.attributes or {}
            for key in self._SCALAR_ATTRIBUTES:
                value = attributes.get(key)
                if not isinstance(value, str) or len(value.strip()) < 5:
                    continue
                if value.strip().lower() not in haystack:
                    continue
                label = key.replace("_", " ")
                return AdjudicationProposal(
                    status=VerificationStatus.VERIFIED,
                    confidence=0.92,
                    explanation=(
                        f'The claim states the {label} as "{value}". Trusted source '
                        f"'{item.title}' records exactly that value, so the detail in the "
                        "content matches the knowledge base character for character."
                    ),
                    cited_evidence_ids=[item.record_id],
                    adjudicator=self.name,
                )

            # Drivetrain is stored as a list of available options rather than a scalar.
            drivetrains = attributes.get("drivetrain")
            if isinstance(drivetrains, list):
                for option in drivetrains:
                    if isinstance(option, str) and len(option) > 3 and option.lower() in haystack:
                        return AdjudicationProposal(
                            status=VerificationStatus.VERIFIED,
                            confidence=0.9,
                            explanation=(
                                f'The claim references "{option}". Trusted source '
                                f"'{item.title}' lists it among the available drivetrains "
                                "for this vehicle."
                            ),
                            cited_evidence_ids=[item.record_id],
                            adjudicator=self.name,
                        )
        return None


# ---------------------------------------------------------------------------
# LLM
# ---------------------------------------------------------------------------


class LLMAdjudicator:
    """Model-based adjudication, constrained to the supplied evidence."""

    name = "claude"

    def __init__(self, provider: LLMProvider, *, effort: str = "high") -> None:
        self._provider = provider
        self._effort = effort
        self.name = provider.name

    def adjudicate(
        self,
        *,
        claim: Claim,
        evidence: Sequence[Evidence],
        scope: TenantScope,
        as_of: date,
    ) -> Optional[AdjudicationProposal]:
        if not self._provider.available:
            return None

        blocks = [
            {
                "id": item.record_id,
                "source_type": item.source_type.value,
                "trust_level": item.trust_level.value,
                "collection": item.collection,
                "validity": self._validity(item),
                "text": item.excerpt,
            }
            for item in evidence
        ]

        message = build_adjudication_user_message(
            dealer_name=scope.dealer_name,
            brand=scope.brand,
            claim_text=claim.text,
            claim_verbatim=claim.verbatim,
            category=claim.category.value,
            vehicle=str(claim.vehicle) if claim.vehicle else "not identified",
            as_of=as_of.isoformat(),
            evidence_blocks=blocks,
        )

        try:
            response = self._provider.structured(
                system=ADJUDICATION_SYSTEM,
                user=message,
                schema=ADJUDICATION_SCHEMA,
                max_tokens=4000,
                effort=self._effort,
            )
        except (LLMProviderError, AdjudicationError) as exc:
            logger.warning("Adjudicator unavailable for claim %s: %s", claim.id, exc)
            return AdjudicationProposal(
                status=VerificationStatus.NEEDS_HUMAN_REVIEW,
                confidence=0.0,
                explanation=(
                    "The adjudication service was unavailable for this claim "
                    f"({exc.__class__.__name__}), so no machine judgement was made. The "
                    "claim is routed to a specialist rather than assumed correct."
                ),
                adjudicator=f"{self.name}:unavailable",
            )

        if response.refused:
            return AdjudicationProposal(
                status=VerificationStatus.NEEDS_HUMAN_REVIEW,
                confidence=0.0,
                explanation=(
                    "The adjudication model declined to process this claim. No verdict was "
                    "produced; a specialist must review it manually."
                ),
                adjudicator=f"{self.name}:refused",
            )

        data = response.data
        try:
            status = VerificationStatus(data["status"])
        except (KeyError, ValueError):
            logger.warning("Adjudicator returned an unusable status for claim %s", claim.id)
            status = VerificationStatus.NEEDS_HUMAN_REVIEW

        return AdjudicationProposal(
            status=status,
            confidence=float(data.get("confidence") or 0.0),
            explanation=(data.get("explanation") or "").strip(),
            cited_evidence_ids=list(data.get("cited_evidence_ids") or []),
            recommended_correction=data.get("recommended_correction") or None,
            missing_evidence=list(data.get("missing_evidence") or []),
            adjudicator=self.name,
        )

    @staticmethod
    def _validity(item: Evidence) -> str:  # noqa: D102
        if item.effective_from or item.effective_to:
            start = item.effective_from.isoformat() if item.effective_from else "unstated"
            end = item.effective_to.isoformat() if item.effective_to else "unstated"
            return f"effective {start} to {end}"
        if item.published_at:
            return f"published {item.published_at.isoformat()}"
        return "no stated validity window"


def _subject_phrase(claim: Claim, trim: Optional[object]) -> str:
    """Grammatical subject for a correction sentence.

    Produces "the 2026 Aurora Vertex Sport" when the vehicle is known and
    "this vehicle" when it is not — never "the this vehicle".
    """
    trim_text = f" {trim}" if trim else ""
    if claim.vehicle and claim.vehicle.key:
        return f"the {claim.vehicle.key}{trim_text}".replace(
            f"{claim.vehicle.trim} {claim.vehicle.trim}", str(claim.vehicle.trim)
        )
    return f"the{trim_text} configuration" if trim else "this vehicle"
