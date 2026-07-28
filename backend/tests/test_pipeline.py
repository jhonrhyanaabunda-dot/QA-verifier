"""End-to-end pipeline behaviour.

Runs the real article through the real pipeline against the fixture knowledge base and
asserts that each class of problem is actually caught. These are the tests that would
fail if a refactor quietly stopped detecting fabricated colours or expired offers.
"""

from __future__ import annotations

from app.domain.enums import (
    ContentType,
    ExportFormat,
    FindingType,
    HallucinationKind,
    SourceFormat,
    VerificationStatus,
)
from tests.conftest import build_container, sample_article


def _run():
    container = build_container()
    result = container.pipeline.run(
        raw=sample_article(),
        dealer_slug="example-motors",
        content_type=ContentType.BLOG_ARTICLE,
        source_format=SourceFormat.MARKDOWN,
        filename="vertex-review.md",
    )
    assert result.succeeded, f"Pipeline failed: {result.run.error}"
    return container, result.bundle


def test_pipeline_completes_and_extracts_claims() -> None:
    _, bundle = _run()
    assert len(bundle.report.verdicts) >= 15, "Expected the article to yield many claims."
    assert bundle.report.summary.total_claims == len(bundle.report.verdicts)


def test_correct_specification_is_verified() -> None:
    """201 horsepower matches the spec pack exactly and must pass."""
    _, bundle = _run()
    verified = [v for v in bundle.report.verdicts if v.status is VerificationStatus.VERIFIED]
    assert verified, "Nothing verified — the deterministic path is not matching evidence."
    assert any("201 horsepower" in v.claim_text for v in verified)


def test_wrong_specification_is_marked_false_with_a_correction() -> None:
    """The article claims 5,000 lb towing; the spec says 3,500 lb."""
    _, bundle = _run()
    false_claims = [v for v in bundle.report.verdicts if v.status is VerificationStatus.FALSE]
    towing = [v for v in false_claims if "5,000 pounds" in v.claim_text]
    assert towing, "The fabricated towing figure was not caught."
    assert "3500" in (towing[0].recommended_correction or "").replace(".0", "")
    assert towing[0].evidence, "A FALSE verdict must cite the contradicting record."


def test_expired_offer_is_outdated_not_verified() -> None:
    _, bundle = _run()
    outdated = [v for v in bundle.report.verdicts if v.status is VerificationStatus.OUTDATED]
    assert outdated, "The expired June lease offer was not flagged."
    assert any("319" in v.claim_text for v in outdated)


def test_unsupported_superlative_is_flagged() -> None:
    _, bundle = _run()
    marketing = [
        f for f in bundle.report.findings if f.type is FindingType.UNSUPPORTED_MARKETING
    ]
    assert marketing, "No unsupported marketing claim was reported."
    assert any("best" in f.title.lower() for f in marketing)


def test_fabricated_entities_are_detected() -> None:
    """Colour, package and trim that do not exist in the closed world."""
    _, bundle = _run()
    kinds = {
        f.hallucination_kind
        for f in bundle.report.findings
        if f.type is FindingType.HALLUCINATION
    }
    assert HallucinationKind.INVALID_COLOR in kinds, "Fabricated paint name not caught."
    assert HallucinationKind.FABRICATED_PACKAGE in kinds, "Fabricated package not caught."
    assert HallucinationKind.WRONG_TRIM_NAME in kinds, "Fabricated trim not caught."


def test_internal_contradiction_is_detected() -> None:
    """201 hp in one section, 215 hp in another, same vehicle and trim."""
    _, bundle = _run()
    contradictions = [
        f for f in bundle.report.findings if f.type is FindingType.CONTRADICTION
    ]
    assert contradictions, "The horsepower contradiction was not reported."
    assert len(contradictions[0].claim_ids) >= 2
    assert len(contradictions[0].quotes) >= 2, "Both conflicting statements must be shown."


def test_qa_rule_engine_fires_on_prohibited_safety_language() -> None:
    _, bundle = _run()
    titles = " ".join(f.title for f in bundle.report.findings)
    assert "forbid-absolute-safety" in titles, "The declarative QA rule did not fire."


def test_oem_terminology_violation_is_reported() -> None:
    _, bundle = _run()
    oem = [f for f in bundle.report.findings if f.type is FindingType.OEM_COMPLIANCE]
    assert any("SafeGuard360" in f.title for f in oem), "Incorrect product name not caught."


def test_correct_product_name_is_not_reported() -> None:
    """"Aurora SafeGuard 360" is correct and must not be flagged as a violation."""
    _, bundle = _run()
    oem = [f for f in bundle.report.findings if f.type is FindingType.OEM_COMPLIANCE]
    assert not any(
        f.title.endswith('"Aurora SafeGuard"') for f in oem
    ), "The correct product name was reported as a terminology violation."


def test_truth_score_blocks_publication() -> None:
    _, bundle = _run()
    summary = bundle.report.summary
    assert summary.truth_score < 60.0, "A document this broken must not score as publishable."
    assert "DO NOT PUBLISH" in summary.publication_recommendation
    assert bundle.plan.blocking_count > 0


def test_remediation_plan_is_ordered_and_actionable() -> None:
    _, bundle = _run()
    items = bundle.plan.items
    assert items, "The remediation plan is empty."
    assert items[0].blocking, "Blocking items must sort first."
    for item in items:
        assert item.action.strip(), "Every remediation item must state an action."
        assert item.reason.strip(), "Every remediation item must state a reason."


def test_json_export_round_trips() -> None:
    import json

    container, bundle = _run()
    export = container.reporting.export(bundle, ExportFormat.JSON)
    data = json.loads(export.content.decode("utf-8"))
    assert data["schema"] == "automotive-truth-engine/report/v1"
    assert len(data["verdicts"]) == len(bundle.report.verdicts)
    assert data["summary"]["truth_score"] == bundle.report.summary.truth_score


def test_csv_export_contains_every_section() -> None:
    container, bundle = _run()
    export = container.reporting.export(bundle, ExportFormat.CSV)
    text = export.content.decode("utf-8")
    for section in ("EXECUTIVE SUMMARY", "CLAIMS", "FINDINGS", "REMEDIATION PLAN"):
        assert section in text, f"CSV export is missing the {section} section."


def test_degradation_is_reported_when_no_model_is_configured() -> None:
    """Running without an API key must be visible in the report, not silent."""
    _, bundle = _run()
    assert any(
        "rule set" in note.lower() or "no llm provider" in note.lower()
        for note in bundle.degradations
    ), "The report did not disclose that model-assisted extraction was unavailable."
