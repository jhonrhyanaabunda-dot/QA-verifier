"""Verification policy gates.

These tests pin the platform's core promise: a claim cannot be marked VERIFIED
without qualifying evidence, and every gate that downgrades a verdict does so for a
stated reason.
"""

from __future__ import annotations

from datetime import date

from app.domain.enums import (
    ClaimCategory,
    Severity,
    SourceType,
    TrustLevel,
    VerificationStatus,
)
from app.domain.models import Claim, Evidence, TenantScope, VehicleReference
from app.modules.verification.policy import AdjudicationProposal, VerificationPolicy

SCOPE = TenantScope(
    dealer_slug="example-motors", dealer_name="Example Motors Aurora", brand="Aurora"
)
AS_OF = date(2026, 7, 28)


def _claim(category: ClaimCategory = ClaimCategory.HORSEPOWER, **kwargs) -> Claim:
    defaults = dict(
        document_id="doc_1",
        text="The 2026 Aurora Vertex Base produces 201 horsepower.",
        verbatim="The 2026 Aurora Vertex Base produces 201 horsepower.",
        block_index=0,
        locator="Paragraph #1",
        category=category,
        vehicle=VehicleReference(year=2026, make="Aurora", model="Vertex", trim="Base"),
    )
    defaults.update(kwargs)
    return Claim(**defaults)


def _evidence(
    *,
    trust: TrustLevel = TrustLevel.OEM_OFFICIAL,
    source: SourceType = SourceType.OEM_SPECIFICATION,
    score: float = 0.9,
    effective_from: date = None,
    effective_to: date = None,
) -> Evidence:
    return Evidence(
        source_type=source,
        trust_level=trust,
        record_id="rec_1",
        collection="oem.spec.horsepower",
        title="2026 Aurora Vertex Base — horsepower",
        excerpt="The 2026 Aurora Vertex Base has a horsepower of 201 hp.",
        locator="knowledge/oem/aurora/specs/2026-vertex.yaml#trims[0].horsepower",
        retrieval_score=score,
        vehicle_key="2026 Aurora Vertex",
        effective_from=effective_from,
        effective_to=effective_to,
        attributes={"attribute": "horsepower", "value": 201, "unit": "hp", "trim": "Base"},
    )


def _policy() -> VerificationPolicy:
    return VerificationPolicy(min_confidence=0.70, current_model_year=2026)


# ---------------------------------------------------------------------------


def test_no_evidence_can_never_be_verified() -> None:
    """The core invariant. This must hold no matter what the adjudicator proposes."""
    verdict = _policy().finalize(
        claim=_claim(),
        evidence=[],
        proposal=AdjudicationProposal(
            status=VerificationStatus.VERIFIED,
            confidence=0.99,
            explanation="I am confident this is correct based on my own knowledge.",
        ),
        scope=SCOPE,
        as_of=AS_OF,
    )
    assert verdict.status is VerificationStatus.UNSUPPORTED
    assert verdict.confidence == 0.0
    assert verdict.missing_evidence, "An UNSUPPORTED verdict must name the missing evidence."
    assert any("Gate 1" in note for note in verdict.policy_notes)


def test_verified_requires_evidence_and_survives_when_present() -> None:
    verdict = _policy().finalize(
        claim=_claim(),
        evidence=[_evidence()],
        proposal=AdjudicationProposal(
            status=VerificationStatus.VERIFIED,
            confidence=0.95,
            explanation="The specification records 201 hp, matching the claim exactly.",
            cited_evidence_ids=["rec_1"],
        ),
        scope=SCOPE,
        as_of=AS_OF,
    )
    assert verdict.status is VerificationStatus.VERIFIED
    assert verdict.confidence >= 0.70
    assert verdict.trusted_source is SourceType.OEM_SPECIFICATION
    assert verdict.evidence


def test_unverified_seed_data_cannot_substantiate() -> None:
    """Trust ceiling: sample data may inform a reviewer but never prove a claim."""
    verdict = _policy().finalize(
        claim=_claim(),
        evidence=[_evidence(trust=TrustLevel.SAMPLE_UNVERIFIED)],
        proposal=AdjudicationProposal(
            status=VerificationStatus.VERIFIED,
            confidence=0.95,
            explanation="The specification records 201 hp, matching the claim exactly.",
            cited_evidence_ids=["rec_1"],
        ),
        scope=SCOPE,
        as_of=AS_OF,
    )
    assert verdict.status is VerificationStatus.NEEDS_HUMAN_REVIEW
    assert verdict.confidence <= TrustLevel.SAMPLE_UNVERIFIED.confidence_ceiling
    assert any("Gate 2" in note for note in verdict.policy_notes)


def test_expired_offer_resolves_to_outdated() -> None:
    verdict = _policy().finalize(
        claim=_claim(category=ClaimCategory.LEASE_OFFER),
        evidence=[
            _evidence(
                trust=TrustLevel.CLIENT_VERIFIED,
                source=SourceType.CLIENT_KNOWLEDGE_BASE,
                effective_from=date(2026, 6, 1),
                effective_to=date(2026, 6, 30),
            )
        ],
        proposal=AdjudicationProposal(
            status=VerificationStatus.VERIFIED,
            confidence=0.95,
            explanation="The offer record matches the advertised payment exactly.",
            cited_evidence_ids=["rec_1"],
        ),
        scope=SCOPE,
        as_of=AS_OF,
    )
    assert verdict.status is VerificationStatus.OUTDATED
    assert verdict.recommended_correction
    assert any("Gate 3" in note for note in verdict.policy_notes)


def test_low_confidence_verified_is_escalated() -> None:
    verdict = _policy().finalize(
        claim=_claim(),
        evidence=[_evidence(score=0.05)],
        proposal=AdjudicationProposal(
            status=VerificationStatus.VERIFIED,
            confidence=0.30,
            explanation="The specification appears to record a matching figure.",
            cited_evidence_ids=["rec_1"],
        ),
        scope=SCOPE,
        as_of=AS_OF,
    )
    assert verdict.status is VerificationStatus.NEEDS_HUMAN_REVIEW
    assert any("Gate 5" in note for note in verdict.policy_notes)


def test_stale_model_year_resolves_to_outdated() -> None:
    verdict = _policy().finalize(
        claim=_claim(
            vehicle=VehicleReference(year=2023, make="Aurora", model="Vertex", trim="Base")
        ),
        evidence=[_evidence()],
        proposal=AdjudicationProposal(
            status=VerificationStatus.VERIFIED,
            confidence=0.95,
            explanation="The specification records a matching figure for that year.",
            cited_evidence_ids=["rec_1"],
        ),
        scope=SCOPE,
        as_of=AS_OF,
    )
    assert verdict.status is VerificationStatus.OUTDATED
    assert any("Gate 4" in note for note in verdict.policy_notes)


def test_false_without_a_correction_is_escalated_not_published() -> None:
    evidence = _evidence()
    stripped = evidence.model_copy(update={"attributes": {}})
    verdict = _policy().finalize(
        claim=_claim(),
        evidence=[stripped],
        proposal=AdjudicationProposal(
            status=VerificationStatus.FALSE,
            confidence=0.9,
            explanation="The specification disagrees with the claim as written.",
            cited_evidence_ids=["rec_1"],
        ),
        scope=SCOPE,
        as_of=AS_OF,
    )
    assert verdict.status is VerificationStatus.NEEDS_HUMAN_REVIEW
    assert any("Gate 6" in note for note in verdict.policy_notes)


def test_every_verdict_carries_a_substantive_explanation() -> None:
    verdict = _policy().finalize(
        claim=_claim(),
        evidence=[_evidence()],
        proposal=AdjudicationProposal(
            status=VerificationStatus.VERIFIED,
            confidence=0.95,
            explanation="",  # adjudicator returned nothing useful
            cited_evidence_ids=["rec_1"],
        ),
        scope=SCOPE,
        as_of=AS_OF,
    )
    assert len(verdict.explanation) >= 20, "A verdict must never be a bare pass/fail."


def test_severity_reflects_category_stakes() -> None:
    verdict = _policy().finalize(
        claim=_claim(category=ClaimCategory.PRICING),
        evidence=[_evidence(trust=TrustLevel.CLIENT_VERIFIED)],
        proposal=AdjudicationProposal(
            status=VerificationStatus.UNSUPPORTED,
            confidence=0.0,
            explanation="Nothing in the knowledge base addresses this pricing claim.",
            missing_evidence=["A current dated price record."],
        ),
        scope=SCOPE,
        as_of=AS_OF,
    )
    assert verdict.severity is Severity.CRITICAL
