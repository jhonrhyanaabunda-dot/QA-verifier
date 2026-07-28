"""Verification policy — the hard gates.

This module is the safety kernel of the platform. An adjudicator (deterministic or
model-based) proposes an outcome; the policy decides what the engine is *allowed* to
publish. Every rule here is enforced in code so that no prompt change, model update,
or provider swap can weaken it.

The gates, in order:

1. **No evidence ⇒ never VERIFIED.** An empty evidence set forces `UNSUPPORTED` with
   a named evidence gap, regardless of what the adjudicator returned.
2. **Trust ceiling.** Evidence whose `trust_level` does not permit substantiation
   (unverified seed data, un-signed-off client submissions) caps the verdict at
   `NEEDS_HUMAN_REVIEW`.
3. **Effective dating.** A commercial claim resting on an offer outside its validity
   window resolves to `OUTDATED`, never `VERIFIED`.
4. **Model-year currency.** A specification claim about a superseded model year is
   `OUTDATED`.
5. **Confidence floor.** A `VERIFIED` verdict below the configured confidence floor is
   downgraded to `NEEDS_HUMAN_REVIEW`.
6. **Justification completeness.** `FALSE` without a correction and `UNSUPPORTED`
   without a named gap are structurally invalid; the policy fills them or downgrades.

Rule 1 is the platform's core promise. Everything else is defence in depth.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from typing import Optional, Sequence

from app.domain.enums import (
    ClaimCategory,
    ClaimFamily,
    Severity,
    TrustLevel,
    VerificationStatus,
)
from app.domain.models import Claim, Evidence, TenantScope, Verdict
from app.domain.scoring import (
    compute_confidence,
    highest_precedence_source,
    resolve_severity,
)

logger = logging.getLogger(__name__)

#: Categories whose truth depends on an offer being currently in force.
_TIME_BOUND_CATEGORIES = {
    ClaimCategory.LEASE_OFFER,
    ClaimCategory.FINANCE_OFFER,
    ClaimCategory.PRICING,
    ClaimCategory.AVAILABILITY,
}


@dataclass
class AdjudicationProposal:
    """What an adjudicator suggests, before policy is applied."""

    status: VerificationStatus
    confidence: float
    explanation: str
    cited_evidence_ids: list[str] = field(default_factory=list)
    recommended_correction: Optional[str] = None
    missing_evidence: list[str] = field(default_factory=list)
    adjudicator: str = "deterministic"


class VerificationPolicy:
    """Applies the non-negotiable gates and produces the final `Verdict`."""

    def __init__(
        self,
        *,
        min_confidence: float = 0.70,
        current_model_year: int = 2026,
    ) -> None:
        self._min_confidence = min_confidence
        self._current_model_year = current_model_year

    def finalize(
        self,
        *,
        claim: Claim,
        evidence: Sequence[Evidence],
        proposal: AdjudicationProposal,
        scope: TenantScope,
        as_of: date,
    ) -> Verdict:
        """Turn a proposal plus its evidence into a publishable verdict."""
        notes: list[str] = []
        status = proposal.status
        cited = self._cited(evidence, proposal.cited_evidence_ids)
        correction = proposal.recommended_correction
        missing = list(proposal.missing_evidence)
        explanation = proposal.explanation.strip()

        # --- Gate 1: evidence is mandatory for any positive finding -------
        if not evidence:
            if status is not VerificationStatus.UNSUPPORTED:
                notes.append(
                    f"Gate 1 (no evidence): adjudicator proposed {status.value}; forced to "
                    "UNSUPPORTED because no trusted-source record was retrieved."
                )
                status = VerificationStatus.UNSUPPORTED
            if not missing:
                missing = self._describe_missing_evidence(claim, scope)
            explanation = explanation or self._no_evidence_explanation(claim, scope)
            return self._build(
                claim=claim,
                status=status,
                confidence=0.0,
                evidence=[],
                explanation=explanation,
                correction=correction,
                missing=missing,
                notes=notes,
                adjudicator=proposal.adjudicator,
            )

        confidence = compute_confidence(cited or evidence, proposal.confidence, as_of)

        # --- Gate 2: trust ceiling ----------------------------------------
        if status is VerificationStatus.VERIFIED:
            basis = cited or list(evidence)
            if not any(e.trust_level.permits_verified_status for e in basis):
                weakest = min(basis, key=lambda e: e.trust_level.confidence_ceiling)
                notes.append(
                    f"Gate 2 (trust ceiling): the supporting record is "
                    f"'{weakest.trust_level.value}' and may not substantiate a claim."
                )
                status = VerificationStatus.NEEDS_HUMAN_REVIEW
                explanation += (
                    f" The only supporting record ({weakest.title}) carries trust level "
                    f"'{weakest.trust_level.value}', which is not sufficient to publish "
                    "this claim as verified. A specialist must confirm it against an "
                    "official source."
                )

        # --- Gate 3: effective dating -------------------------------------
        if claim.category in _TIME_BOUND_CATEGORIES and status in (
            VerificationStatus.VERIFIED,
            VerificationStatus.AMBIGUOUS,
        ):
            basis = cited or list(evidence)
            dated = [e for e in basis if e.effective_from or e.effective_to]
            if dated and not any(e.is_effective_on(as_of) for e in dated):
                expired = max(
                    dated, key=lambda e: (e.effective_to or date.min)
                )
                notes.append("Gate 3 (effective dating): supporting offer is outside its window.")
                status = VerificationStatus.OUTDATED
                window = self._format_window(expired)
                explanation += (
                    f" The supporting offer record was valid {window}, which does not "
                    f"include the review date {as_of.isoformat()}. This claim describes "
                    "an offer that is no longer in force."
                )
                correction = correction or (
                    "Replace with the current offer for this vehicle, or remove the offer "
                    "entirely until a current one is supplied by the client."
                )

        # --- Gate 4: model-year currency ----------------------------------
        if (
            status is VerificationStatus.VERIFIED
            and claim.vehicle
            and claim.vehicle.year
            and claim.vehicle.year < self._current_model_year - 1
            and claim.category.family is ClaimFamily.VEHICLE
        ):
            notes.append(
                f"Gate 4 (model year): claim describes a {claim.vehicle.year} vehicle; "
                f"current model year is {self._current_model_year}."
            )
            status = VerificationStatus.OUTDATED
            explanation += (
                f" The claim is about a {claim.vehicle.year} model. Even though the "
                "specification matched that year's records, publishing it as current "
                f"content is misleading in the {self._current_model_year} model year."
            )
            correction = correction or (
                f"Update the reference to the {self._current_model_year} model year and "
                "re-verify the specification against that year's records."
            )

        # --- Gate 5: confidence floor -------------------------------------
        if status is VerificationStatus.VERIFIED and confidence < self._min_confidence:
            notes.append(
                f"Gate 5 (confidence floor): {confidence:.2f} < {self._min_confidence:.2f}."
            )
            status = VerificationStatus.NEEDS_HUMAN_REVIEW
            explanation += (
                f" Calculated confidence is {confidence:.2f}, below the {self._min_confidence:.2f} "
                "publication threshold, so this claim requires specialist sign-off."
            )

        # --- Gate 6: justification completeness ---------------------------
        if status is VerificationStatus.FALSE and not correction:
            correction = self._correction_from_evidence(claim, cited or list(evidence))
            if correction is None:
                notes.append(
                    "Gate 6 (justification): FALSE proposed without a derivable correction."
                )
                status = VerificationStatus.NEEDS_HUMAN_REVIEW
                explanation += (
                    " The evidence contradicts the claim but does not contain a value that "
                    "can be substituted directly, so a specialist must write the correction."
                )

        if status is VerificationStatus.UNSUPPORTED and not missing:
            missing = self._describe_missing_evidence(claim, scope)

        if len(explanation) < 20:
            explanation = self._fallback_explanation(claim, status, cited or list(evidence))

        return self._build(
            claim=claim,
            status=status,
            confidence=confidence,
            evidence=cited or list(evidence),
            explanation=explanation.strip(),
            correction=correction,
            missing=missing,
            notes=notes,
            adjudicator=proposal.adjudicator,
        )

    # -- construction ------------------------------------------------------

    def _build(
        self,
        *,
        claim: Claim,
        status: VerificationStatus,
        confidence: float,
        evidence: Sequence[Evidence],
        explanation: str,
        correction: Optional[str],
        missing: list[str],
        notes: list[str],
        adjudicator: str,
    ) -> Verdict:
        severity = resolve_severity(claim.baseline_severity, status, confidence)
        # Never claim a severity of LOW for something a human must still look at.
        if status is VerificationStatus.NEEDS_HUMAN_REVIEW and severity is Severity.LOW:
            severity = Severity.MEDIUM

        return Verdict(
            claim_id=claim.id,
            claim_text=claim.text,
            claim_locator=claim.locator,
            category=claim.category,
            status=status,
            confidence=confidence,
            severity=severity,
            trusted_source=highest_precedence_source(evidence),
            evidence=list(evidence),
            explanation=explanation,
            recommended_correction=correction,
            missing_evidence=missing,
            policy_notes=notes,
            adjudicator=adjudicator,
        )

    # -- helpers -----------------------------------------------------------

    @staticmethod
    def _cited(evidence: Sequence[Evidence], cited_ids: Sequence[str]) -> list[Evidence]:
        """Evidence the adjudicator actually relied on, if it named any."""
        if not cited_ids:
            return list(evidence)
        by_id = {e.record_id: e for e in evidence}
        picked = [by_id[i] for i in cited_ids if i in by_id]
        return picked or list(evidence)

    @staticmethod
    def _format_window(evidence: Evidence) -> str:
        start = evidence.effective_from.isoformat() if evidence.effective_from else "an unstated date"
        end = evidence.effective_to.isoformat() if evidence.effective_to else "an unstated date"
        return f"from {start} to {end}"

    def _describe_missing_evidence(self, claim: Claim, scope: TenantScope) -> list[str]:
        """Name the exact records that would settle this claim.

        Being specific here is what makes an `UNSUPPORTED` verdict actionable: the
        reviewer learns which spec pack or intake field to go and fetch, rather than
        being told the system could not decide.
        """
        gaps: list[str] = []
        family = claim.category.family

        if family is ClaimFamily.VEHICLE:
            vehicle = claim.vehicle.key if claim.vehicle and claim.vehicle.key else "the vehicle"
            attribute = (
                claim.numerics[0].attribute.replace("_", " ")
                if claim.numerics
                else claim.category.value.replace("_", " ").lower()
            )
            gaps.append(
                f"Official {scope.brand} specification record for {vehicle} covering "
                f"{attribute}."
            )
            if claim.vehicle and not claim.vehicle.trim:
                gaps.append(
                    "The claim does not state a trim; a trim-level specification record is "
                    "needed because figures differ between trims."
                )
        elif family is ClaimFamily.COMMERCIAL:
            gaps.append(
                f"A current, dated offer record for {scope.dealer_name} covering "
                f"{claim.category.value.replace('_', ' ').lower()}, with its effective window."
            )
            gaps.append("The applicable legal disclaimer for that offer.")
        elif family is ClaimFamily.DEALER:
            gaps.append(
                f"{scope.dealer_name} knowledge-base record for "
                f"{claim.category.value.replace('_', ' ').lower()} "
                "(supplied through client intake)."
            )
        else:
            gaps.append(
                "A citable, dated third-party source naming the comparison set that would "
                "substantiate this marketing claim."
            )
        return gaps

    def _no_evidence_explanation(self, claim: Claim, scope: TenantScope) -> str:
        return (
            f"No record in {scope.dealer_name}'s knowledge base or in the {scope.brand} "
            "specification packs addresses this claim, so it cannot be verified. The "
            "engine will not infer an answer from model knowledge. This is a gap in the "
            "knowledge base, not necessarily an error in the content — but the statement "
            "must not be published until a trusted source confirms it."
        )

    @staticmethod
    def _fallback_explanation(
        claim: Claim, status: VerificationStatus, evidence: Sequence[Evidence]
    ) -> str:
        citation = evidence[0].title if evidence else "no record"
        return (
            f"Status {status.value} for a {claim.category.value.replace('_', ' ').lower()} "
            f"claim, decided against '{citation}'. The adjudicator did not supply adequate "
            "reasoning, so this verdict is reported for specialist review rather than "
            "acted upon automatically."
        )

    @staticmethod
    def _correction_from_evidence(claim: Claim, evidence: Sequence[Evidence]) -> Optional[str]:
        """Build a replacement sentence from the contradicting record's own value."""
        for item in evidence:
            attributes = item.attributes or {}
            value = attributes.get("value")
            attribute = attributes.get("attribute")
            if value is None or not attribute:
                continue
            unit = attributes.get("unit") or ""
            label = str(attribute).replace("_", " ")
            vehicle = claim.vehicle.key if claim.vehicle and claim.vehicle.key else "this vehicle"
            trim = attributes.get("trim")
            trim_text = f" {trim}" if trim else ""
            return (
                f"Replace with the figure from the trusted source: the {vehicle}{trim_text} "
                f"has a {label} of {value}{' ' + unit if unit else ''}."
            ).strip()
        return None
