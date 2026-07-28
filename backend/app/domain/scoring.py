"""Deterministic scoring.

Confidence and the Truth Score are computed **in code**, not asked of a language
model. A model contributes one input (how strongly it judges the evidence to entail
the claim); everything else — source precedence, record trust, recency, corroboration
— is arithmetic over facts the engine already knows. This keeps scores stable,
auditable, and reproducible across runs.

All functions here are pure.
"""

from __future__ import annotations

from datetime import date
from typing import Iterable, Optional, Sequence

from app.domain.enums import (
    Severity,
    SourceType,
    TrustLevel,
    VerificationStatus,
)
from app.domain.models import Evidence, ExecutiveSummary, Finding, Verdict

# ---------------------------------------------------------------------------
# Tunables (documented in docs/VERIFICATION_RULES.md)
# ---------------------------------------------------------------------------

#: Relative influence of the adjudicator's own judgement vs. retrieval quality.
ADJUDICATOR_WEIGHT = 0.55
EVIDENCE_WEIGHT = 0.45

#: Each additional independent supporting source adds this much, up to CORROBORATION_CAP.
CORROBORATION_STEP = 0.05
CORROBORATION_CAP = 1.15

#: Confidence decay applied to evidence with no effective/publication date.
UNDATED_EVIDENCE_FACTOR = 0.92

#: Half-life (days) for the recency factor on records dated only by publication.
#: Long, and floored, because a specification does not become less true with age —
#: a 2026 spec sheet is exactly as authoritative in December as it was in January.
#: Genuinely time-bound records (offers, incentives) carry an explicit effective
#: window instead, which is handled separately and much more strictly.
PUBLICATION_HALF_LIFE_DAYS = 730.0
PUBLICATION_DECAY_FLOOR = 0.85

#: How much each status contributes to the Truth Score penalty (0 = harmless).
STATUS_PENALTY: dict[VerificationStatus, float] = {
    VerificationStatus.VERIFIED: 0.00,
    VerificationStatus.AMBIGUOUS: 0.35,
    VerificationStatus.NEEDS_HUMAN_REVIEW: 0.45,
    VerificationStatus.UNSUPPORTED: 0.70,
    VerificationStatus.OUTDATED: 0.85,
    VerificationStatus.FALSE: 1.00,
}

#: A document containing an unresolved CRITICAL blocker cannot score above this.
CRITICAL_TRUTH_SCORE_CAP = 59.0

#: Score thresholds for the publication recommendation.
APPROVE_THRESHOLD = 95.0
REVIEW_THRESHOLD = 80.0


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


# ---------------------------------------------------------------------------
# Confidence
# ---------------------------------------------------------------------------


def evidence_strength(evidence: Sequence[Evidence]) -> float:
    """Best available (retrieval quality x source precedence) across the evidence set.

    Uses the maximum rather than the mean: one exact hit on an official OEM spec is
    worth more than several loose matches, and averaging would punish it.
    """
    if not evidence:
        return 0.0
    return max(clamp(e.retrieval_score) * e.source_type.tier_weight for e in evidence)


def corroboration_factor(evidence: Sequence[Evidence]) -> float:
    """Bonus for agreement across *distinct* trusted sources.

    Counts unique `SourceType`s, so five records from the same spec sheet do not
    masquerade as five independent confirmations.
    """
    if not evidence:
        return 1.0
    distinct = len({e.source_type for e in evidence})
    return min(CORROBORATION_CAP, 1.0 + CORROBORATION_STEP * max(0, distinct - 1))


def recency_factor(evidence: Sequence[Evidence], as_of: date) -> float:
    """Down-weight stale or undated records.

    Records with an explicit effective window that covers `as_of` are treated as
    fully current. Records that merely have a publication date decay smoothly.
    """
    if not evidence:
        return 1.0

    factors: list[float] = []
    for item in evidence:
        if item.effective_from or item.effective_to:
            factors.append(1.0 if item.is_effective_on(as_of) else 0.35)
        elif item.published_at:
            age_days = max(0, (as_of - item.published_at).days)
            decay = 0.5 ** (age_days / PUBLICATION_HALF_LIFE_DAYS)
            factors.append(max(PUBLICATION_DECAY_FLOOR, decay))
        else:
            factors.append(UNDATED_EVIDENCE_FACTOR)
    return max(factors)


def trust_ceiling(evidence: Sequence[Evidence]) -> float:
    """The highest confidence permitted by the *best* record backing the claim."""
    if not evidence:
        return 0.0
    return max(e.trust_level.confidence_ceiling for e in evidence)


def compute_confidence(
    evidence: Sequence[Evidence],
    adjudicator_confidence: float,
    as_of: date,
) -> float:
    """Blend adjudicator judgement with objective evidence quality.

    Returns 0.0 when there is no evidence — the engine has no basis for confidence
    in a claim it could not look up.
    """
    if not evidence:
        return 0.0

    base = (
        ADJUDICATOR_WEIGHT * clamp(adjudicator_confidence)
        + EVIDENCE_WEIGHT * evidence_strength(evidence)
    )
    scored = base * corroboration_factor(evidence) * recency_factor(evidence, as_of)
    return round(clamp(scored, 0.0, trust_ceiling(evidence)), 4)


def highest_precedence_source(evidence: Sequence[Evidence]) -> Optional[SourceType]:
    """The most authoritative source represented in the evidence set."""
    if not evidence:
        return None
    return min((e.source_type for e in evidence), key=lambda s: s.priority)


def lowest_trust_level(evidence: Sequence[Evidence]) -> Optional[TrustLevel]:
    if not evidence:
        return None
    order = list(TrustLevel)
    return max(evidence, key=lambda e: order.index(e.trust_level)).trust_level


# ---------------------------------------------------------------------------
# Severity
# ---------------------------------------------------------------------------


def resolve_severity(
    baseline: Severity,
    status: VerificationStatus,
    confidence: float,
) -> Severity:
    """Adjust a category's baseline severity by how the claim actually resolved.

    A `FALSE` pricing claim stays CRITICAL; an `AMBIGUOUS` interior-colour claim is
    not worth a specialist's afternoon.
    """
    if status is VerificationStatus.VERIFIED:
        return Severity.LOW

    ladder = [Severity.LOW, Severity.MEDIUM, Severity.HIGH, Severity.CRITICAL]
    index = ladder.index(baseline)

    if status is VerificationStatus.FALSE:
        index = min(len(ladder) - 1, index + 1)
    elif status in (VerificationStatus.OUTDATED, VerificationStatus.UNSUPPORTED):
        pass  # keep the category baseline
    elif status in (VerificationStatus.AMBIGUOUS, VerificationStatus.NEEDS_HUMAN_REVIEW):
        index = max(0, index - 1)

    # A high-confidence machine decision on a low-stakes category can be de-escalated.
    if status is VerificationStatus.AMBIGUOUS and confidence >= 0.85:
        index = max(0, index - 1)

    return ladder[index]


# ---------------------------------------------------------------------------
# Truth Score
# ---------------------------------------------------------------------------


def _finding_penalty(findings: Iterable[Finding]) -> float:
    return sum(f.severity.weight for f in findings)


def compute_truth_score(verdicts: Sequence[Verdict], findings: Sequence[Finding]) -> float:
    """Overall publishability of a document, 0-100.

    The score is a severity-weighted share of *avoided* risk:

        penalty  = Σ severity_weight(v) × status_penalty(v)  +  Σ severity_weight(f)
        capacity = Σ severity_weight(v)  +  Σ severity_weight(f)
        score    = 100 × (1 − penalty / capacity)

    Normalizing by capacity keeps long documents comparable to short ones, while
    the severity weights ensure one false lease payment outweighs a dozen quibbles
    about interior trim. A document with any unresolved CRITICAL issue is capped at
    `CRITICAL_TRUTH_SCORE_CAP` so it can never read as "nearly clean".
    """
    if not verdicts and not findings:
        return 100.0

    verdict_penalty = sum(v.severity.weight * STATUS_PENALTY[v.status] for v in verdicts)
    verdict_capacity = sum(v.severity.weight for v in verdicts)

    finding_penalty = _finding_penalty(findings)
    finding_capacity = finding_penalty  # a finding is, by definition, fully realised risk

    capacity = verdict_capacity + finding_capacity
    if capacity <= 0:
        return 100.0

    score = 100.0 * (1.0 - (verdict_penalty + finding_penalty) / capacity)

    has_critical_blocker = any(
        v.severity is Severity.CRITICAL and v.is_blocking for v in verdicts
    ) or any(f.severity is Severity.CRITICAL for f in findings)
    if has_critical_blocker:
        score = min(score, CRITICAL_TRUTH_SCORE_CAP)

    return round(max(0.0, min(100.0, score)), 2)


def publication_recommendation(score: float, verdicts: Sequence[Verdict]) -> str:
    """Plain-language gate decision shown at the top of every report."""
    critical_blockers = [
        v for v in verdicts if v.severity is Severity.CRITICAL and v.is_blocking
    ]
    if critical_blockers:
        return (
            f"DO NOT PUBLISH — {len(critical_blockers)} critical claim(s) could not be "
            "substantiated. Resolve every critical finding before this content leaves QA."
        )
    if score >= APPROVE_THRESHOLD:
        return "APPROVED FOR PUBLICATION — all claims resolved against trusted sources."
    if score >= REVIEW_THRESHOLD:
        return (
            "HOLD FOR SPECIALIST REVIEW — the substance is sound but unresolved claims "
            "remain. A QA specialist should clear them before publication."
        )
    return (
        "RETURN TO AUTHOR — too many claims lack trusted-source support to publish. "
        "Rework using the recommended corrections, then resubmit."
    )


# ---------------------------------------------------------------------------
# Executive summary
# ---------------------------------------------------------------------------


def build_summary(
    verdicts: Sequence[Verdict],
    findings: Sequence[Finding],
) -> ExecutiveSummary:
    """Aggregate verdicts and findings into the report header."""
    from app.domain.enums import FindingType  # local import keeps the module import-light

    def count(status: VerificationStatus) -> int:
        return sum(1 for v in verdicts if v.status is status)

    decisive = {
        VerificationStatus.VERIFIED,
        VerificationStatus.FALSE,
        VerificationStatus.OUTDATED,
    }
    total = len(verdicts)
    score = compute_truth_score(verdicts, findings)

    critical = sum(1 for v in verdicts if v.severity is Severity.CRITICAL and v.is_blocking)
    critical += sum(1 for f in findings if f.severity is Severity.CRITICAL)
    warnings = sum(1 for v in verdicts if v.is_blocking and v.severity is not Severity.CRITICAL)
    warnings += sum(1 for f in findings if f.severity is not Severity.CRITICAL)

    unverified_note = None
    sample_backed = [
        v
        for v in verdicts
        if any(e.trust_level is TrustLevel.SAMPLE_UNVERIFIED for e in v.evidence)
    ]
    if sample_backed:
        unverified_note = (
            f"{len(sample_backed)} claim(s) were checked against seed data that has not been "
            "verified against an official source. Those verdicts are capped at "
            "NEEDS_HUMAN_REVIEW and must not be treated as substantiation."
        )

    return ExecutiveSummary(
        total_claims=total,
        verified_claims=count(VerificationStatus.VERIFIED),
        false_claims=count(VerificationStatus.FALSE),
        unsupported_claims=count(VerificationStatus.UNSUPPORTED),
        ambiguous_claims=count(VerificationStatus.AMBIGUOUS),
        outdated_claims=count(VerificationStatus.OUTDATED),
        needs_human_review_claims=count(VerificationStatus.NEEDS_HUMAN_REVIEW),
        contradictions=sum(1 for f in findings if f.type is FindingType.CONTRADICTION),
        hallucinations=sum(1 for f in findings if f.type is FindingType.HALLUCINATION),
        critical_errors=critical,
        warnings=warnings,
        truth_score=score,
        publication_recommendation=publication_recommendation(score, verdicts),
        coverage_ratio=round(
            (sum(1 for v in verdicts if v.status in decisive) / total) if total else 0.0, 4
        ),
        unverified_source_warning=unverified_note,
    )
