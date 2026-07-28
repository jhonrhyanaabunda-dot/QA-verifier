"""Exporter contract and shared row shaping.

All four exporters render the same logical table, so the flattening lives here once.
That keeps a CSV, an Excel sheet and a PDF appendix genuinely equivalent — a reviewer
comparing two formats should never find a column that exists in one and not the other.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

from app.domain.enums import ExportFormat, VerificationStatus

if TYPE_CHECKING:  # pragma: no cover - typing only
    from app.modules.reporting.service import ReportBundle


class ExportResult:
    """Rendered bytes plus the metadata an HTTP response or S3 upload needs."""

    __slots__ = ("content", "filename", "media_type")

    def __init__(self, content: bytes, filename: str, media_type: str) -> None:
        self.content = content
        self.filename = filename
        self.media_type = media_type

    def __len__(self) -> int:
        return len(self.content)


class ReportExporter(Protocol):
    format: ExportFormat

    def export(
        self,
        bundle: "ReportBundle",
        *,
        include_evidence: bool = True,
        include_passing_claims: bool = True,
    ) -> ExportResult: ...


#: The canonical claim table. One definition, four renderers.
CLAIM_COLUMNS: list[str] = [
    "claim_id",
    "status",
    "severity",
    "confidence",
    "category",
    "claim",
    "verbatim_locator",
    "trusted_source",
    "evidence_count",
    "evidence_titles",
    "explanation",
    "recommended_correction",
    "missing_evidence",
    "adjudicator",
]

FINDING_COLUMNS: list[str] = [
    "finding_id",
    "type",
    "severity",
    "title",
    "description",
    "locations",
    "quotes",
    "recommendation",
    "detector",
]

PLAN_COLUMNS: list[str] = [
    "order",
    "blocking",
    "severity",
    "title",
    "reason",
    "action",
    "locations",
]


def claim_rows(bundle: "ReportBundle", *, include_passing: bool = True) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for verdict in bundle.report.verdicts:
        if not include_passing and verdict.status is VerificationStatus.VERIFIED:
            continue
        rows.append(
            {
                "claim_id": verdict.claim_id,
                "status": verdict.status.value,
                "severity": verdict.severity.value,
                "confidence": round(verdict.confidence, 4),
                "category": verdict.category.value,
                "claim": verdict.claim_text,
                "verbatim_locator": verdict.claim_locator,
                "trusted_source": verdict.trusted_source.value if verdict.trusted_source else "",
                "evidence_count": len(verdict.evidence),
                "evidence_titles": " | ".join(e.title for e in verdict.evidence),
                "explanation": verdict.explanation,
                "recommended_correction": verdict.recommended_correction or "",
                "missing_evidence": " | ".join(verdict.missing_evidence),
                "adjudicator": verdict.adjudicator,
            }
        )
    return rows


def finding_rows(bundle: "ReportBundle") -> list[dict[str, Any]]:
    return [
        {
            "finding_id": finding.id,
            "type": finding.type.value,
            "severity": finding.severity.value,
            "title": finding.title,
            "description": finding.description,
            "locations": " | ".join(finding.locators),
            "quotes": " | ".join(finding.quotes),
            "recommendation": finding.recommendation,
            "detector": finding.detector,
        }
        for finding in bundle.report.findings
    ]


def plan_rows(bundle: "ReportBundle") -> list[dict[str, Any]]:
    return [
        {
            "order": item.order,
            "blocking": "YES" if item.blocking else "no",
            "severity": item.severity.value,
            "title": item.title,
            "reason": item.reason,
            "action": item.action,
            "locations": " | ".join(item.locators),
        }
        for item in bundle.plan.items
    ]


def summary_rows(bundle: "ReportBundle") -> list[tuple[str, Any]]:
    summary = bundle.report.summary
    rows: list[tuple[str, Any]] = [
        ("Document", bundle.report.document.title or "Untitled"),
        ("Dealership", bundle.report.scope.dealer_name),
        ("Brand", bundle.report.scope.brand),
        ("Content type", bundle.report.document.content_type.value),
        ("Generated at", bundle.report.generated_at.isoformat()),
        ("Engine version", bundle.report.engine_version),
        ("Truth Score", f"{summary.truth_score:.2f} / 100"),
        ("Recommendation", summary.publication_recommendation),
        ("Total claims", summary.total_claims),
        ("Verified", summary.verified_claims),
        ("False", summary.false_claims),
        ("Unsupported", summary.unsupported_claims),
        ("Ambiguous", summary.ambiguous_claims),
        ("Outdated", summary.outdated_claims),
        ("Needs human review", summary.needs_human_review_claims),
        ("Contradictions", summary.contradictions),
        ("Hallucinations", summary.hallucinations),
        ("Critical errors", summary.critical_errors),
        ("Warnings", summary.warnings),
        ("Decisive coverage", f"{summary.coverage_ratio * 100:.1f}%"),
        ("Blocking remediation items", bundle.plan.blocking_count),
        ("Advisory remediation items", bundle.plan.advisory_count),
    ]
    if summary.unverified_source_warning:
        rows.append(("Data caveat", summary.unverified_source_warning))
    for note in bundle.degradations:
        rows.append(("Degradation", note))
    return rows
