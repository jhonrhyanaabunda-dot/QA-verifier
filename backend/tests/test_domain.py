"""Domain-layer units: text handling, scoring, and model invariants."""

from __future__ import annotations

from datetime import date

import pydantic

from app.domain.enums import (
    ClaimCategory,
    Severity,
    SourceType,
    TrustLevel,
    VerificationStatus,
)
from app.domain.models import Evidence, Finding, Verdict
from app.domain.scoring import (
    compute_confidence,
    compute_truth_score,
    publication_recommendation,
)
from app.domain.text import (
    VehicleVocabulary,
    extract_numeric_assertions,
    find_superlatives,
    normalize_text,
    split_sentences,
    tokenize,
)

AS_OF = date(2026, 7, 28)


# --- text -------------------------------------------------------------------


def test_sentence_split_survives_decimals_and_abbreviations() -> None:
    text = "The 5.7L V8 makes 400 hp. It reaches 60 mph in 5.4 seconds. See dealer for details."
    sentences = split_sentences(text)
    assert len(sentences) == 3, sentences
    assert "5.7L V8" in sentences[0]
    assert "5.4 seconds" in sentences[1]


def test_numeric_extraction_maps_units_to_canonical_attributes() -> None:
    found = dict((a, v) for a, v, _u, _r in extract_numeric_assertions(
        "It makes 225 horsepower and 163 lb-ft, returning 28 mpg city and towing 3,500 pounds."
    ))
    assert found["horsepower"] == 225
    assert found["torque"] == 163
    assert found["fuel_economy_city"] == 28
    assert found["towing_capacity"] == 3500


def test_monthly_payment_and_due_at_signing_are_different_attributes() -> None:
    """Both are dollar figures; conflating them makes every lease look contradictory."""
    found = {a for a, _v, _u, _r in extract_numeric_assertions(
        "Lease for $319 per month with $3,299 due at signing."
    )}
    assert "monthly_payment" in found
    assert "due_at_signing" in found
    assert "price" not in found


def test_lease_and_finance_terms_are_distinguished_by_context() -> None:
    lease = {a for a, *_ in extract_numeric_assertions("Lease for 36 months.")}
    finance = {a for a, *_ in extract_numeric_assertions("2.9% APR for 60 months.")}
    assert "lease_term_months" in lease
    assert "finance_term_months" in finance


def test_vocabulary_splits_model_and_trim() -> None:
    vocabulary = VehicleVocabulary(
        makes={"aurora": "Aurora"}, models={"Vertex"}, trims={"vertex": ["Base", "Sport"]}
    )
    result = vocabulary.extract("The 2026 Aurora Vertex Sport tows 3,500 pounds.")
    assert result == {"year": 2026, "make": "Aurora", "model": "Vertex", "trim": "Sport"}


def test_vocabulary_rejects_a_product_name_that_is_not_a_model() -> None:
    """"Aurora SafeGuard 360" is a feature, not a vehicle."""
    vocabulary = VehicleVocabulary(
        makes={"aurora": "Aurora"}, models={"Vertex"}, trims={"vertex": ["Base"]}
    )
    assert vocabulary.extract("Aurora SafeGuard 360 comes standard.") is None


def test_vocabulary_resolves_a_bare_model_mention() -> None:
    """Copy names the make once and then drops it; claims must still resolve."""
    vocabulary = VehicleVocabulary(
        makes={"aurora": "Aurora"}, models={"Vertex"}, trims={"vertex": ["Base"]}
    )
    result = vocabulary.extract("The Vertex Base seats five.")
    assert result is not None
    assert result["make"] == "Aurora" and result["model"] == "Vertex"


def test_vocabulary_does_not_invent_a_trim() -> None:
    vocabulary = VehicleVocabulary(
        makes={"aurora": "Aurora"}, models={"Vertex"}, trims={"vertex": ["Base", "Sport"]}
    )
    result = vocabulary.extract("The Vertex remains a strong used buy.")
    assert result is not None
    assert result["trim"] is None, "An unrecognised word must not become a trim."


def test_superlatives_are_detected() -> None:
    hits = dict(find_superlatives("It is the best SUV and offers best-in-class cargo space."))
    assert "best-in-class" in hits


def test_normalize_preserves_paragraph_structure() -> None:
    assert normalize_text("A  b\n\n\n\nC") == "A b\n\nC"


def test_tokenizer_keeps_discriminating_automotive_tokens() -> None:
    tokens = tokenize("The 5.7L V8 makes 400 lb-ft with AWD/4WD")
    assert "5.7l" in tokens and "lb-ft" in tokens and "awd/4wd" in tokens


# --- scoring ----------------------------------------------------------------


def _evidence(**kwargs) -> Evidence:
    defaults = dict(
        source_type=SourceType.OEM_SPECIFICATION,
        trust_level=TrustLevel.OEM_OFFICIAL,
        record_id="rec",
        collection="oem.spec.horsepower",
        title="spec",
        excerpt="The vehicle has a horsepower of 201 hp.",
        locator="file#path",
        retrieval_score=0.9,
    )
    defaults.update(kwargs)
    return Evidence(**defaults)


def test_confidence_is_zero_without_evidence() -> None:
    assert compute_confidence([], 0.99, AS_OF) == 0.0


def test_confidence_is_capped_by_trust_level() -> None:
    value = compute_confidence(
        [_evidence(trust_level=TrustLevel.SAMPLE_UNVERIFIED)], 1.0, AS_OF
    )
    assert value <= TrustLevel.SAMPLE_UNVERIFIED.confidence_ceiling


def test_corroboration_across_distinct_sources_raises_confidence() -> None:
    single = compute_confidence([_evidence()], 0.8, AS_OF)
    multiple = compute_confidence(
        [_evidence(), _evidence(source_type=SourceType.OEM_PRESS_RELEASE, record_id="rec2")],
        0.8,
        AS_OF,
    )
    assert multiple > single


def test_expired_evidence_is_heavily_discounted() -> None:
    current = compute_confidence(
        [_evidence(effective_from=date(2026, 7, 1), effective_to=date(2026, 8, 31))],
        0.9,
        AS_OF,
    )
    expired = compute_confidence(
        [_evidence(effective_from=date(2026, 6, 1), effective_to=date(2026, 6, 30))],
        0.9,
        AS_OF,
    )
    assert expired < current * 0.6


def _verdict(status: VerificationStatus, severity: Severity) -> Verdict:
    kwargs = dict(
        claim_id="c",
        claim_text="claim",
        category=ClaimCategory.HORSEPOWER,
        status=status,
        confidence=0.9,
        severity=severity,
        explanation="A sufficiently detailed explanation of the outcome for validation.",
    )
    if status is VerificationStatus.VERIFIED:
        kwargs.update(evidence=[_evidence()], trusted_source=SourceType.OEM_SPECIFICATION)
    if status is VerificationStatus.FALSE:
        kwargs.update(recommended_correction="Use the correct figure.")
    if status is VerificationStatus.UNSUPPORTED:
        kwargs.update(missing_evidence=["A specification record."])
    return Verdict(**kwargs)


def test_perfect_document_scores_100() -> None:
    verdicts = [_verdict(VerificationStatus.VERIFIED, Severity.LOW) for _ in range(5)]
    assert compute_truth_score(verdicts, []) == 100.0


def test_one_critical_failure_caps_the_score() -> None:
    verdicts = [_verdict(VerificationStatus.VERIFIED, Severity.LOW) for _ in range(50)]
    verdicts.append(_verdict(VerificationStatus.FALSE, Severity.CRITICAL))
    score = compute_truth_score(verdicts, [])
    assert score <= 59.0, "A critical falsehood must not average away across a long document."


def test_publication_recommendation_blocks_on_critical() -> None:
    verdicts = [_verdict(VerificationStatus.FALSE, Severity.CRITICAL)]
    assert "DO NOT PUBLISH" in publication_recommendation(95.0, verdicts)


# --- model invariants -------------------------------------------------------


def test_verdict_rejects_a_bare_pass_fail_explanation() -> None:
    try:
        Verdict(
            claim_id="c",
            claim_text="claim",
            category=ClaimCategory.HORSEPOWER,
            status=VerificationStatus.AMBIGUOUS,
            confidence=0.5,
            severity=Severity.LOW,
            explanation="Correct",
        )
    except pydantic.ValidationError:
        return
    raise AssertionError("A verdict with no reasoning was accepted.")


def test_verified_verdict_without_evidence_is_structurally_impossible() -> None:
    try:
        Verdict(
            claim_id="c",
            claim_text="claim",
            category=ClaimCategory.HORSEPOWER,
            status=VerificationStatus.VERIFIED,
            confidence=0.9,
            severity=Severity.LOW,
            explanation="This claim matches the trusted specification record exactly.",
            evidence=[],
        )
    except pydantic.ValidationError:
        return
    raise AssertionError("A VERIFIED verdict was constructed with no evidence.")


def test_false_verdict_requires_a_correction() -> None:
    try:
        Verdict(
            claim_id="c",
            claim_text="claim",
            category=ClaimCategory.HORSEPOWER,
            status=VerificationStatus.FALSE,
            confidence=0.9,
            severity=Severity.HIGH,
            explanation="The specification records a different figure from the claim.",
            evidence=[_evidence()],
            trusted_source=SourceType.OEM_SPECIFICATION,
        )
    except pydantic.ValidationError:
        return
    raise AssertionError("A FALSE verdict was accepted with no recommended correction.")
