"""Report, evidence, approval-workflow, and export routes."""

from __future__ import annotations

from typing import Annotated, Optional

from fastapi import APIRouter, Depends, Response

from app.api.v1.deps import AuditDep, ContainerDep, require, resolve_scope
from app.core.errors import ConflictError, NotFoundError
from app.core.security import Permission, Principal
from app.domain.enums import ExportFormat, ReviewStatus
from app.modules.audit.service import AuditAction
from app.modules.reporting.service import ReportBundle
from app.schemas.api import (
    EvidenceOut,
    ExportRequestBody,
    FindingOut,
    RemediationItemOut,
    ReportDetail,
    ReportSummary,
    ReviewTransitionRequest,
    SummaryOut,
    VerdictOut,
)

router = APIRouter(prefix="/reports", tags=["reports"])

ReadPrincipal = Annotated[Principal, Depends(require(Permission.REPORT_READ))]
ExportPrincipal = Annotated[Principal, Depends(require(Permission.REPORT_EXPORT))]
ApprovePrincipal = Annotated[Principal, Depends(require(Permission.REVIEW_APPROVE))]

#: Legal transitions in the approval workflow. Anything not listed is rejected, so a
#: report cannot jump from DRAFT straight to PUBLISHED without a review step.
_ALLOWED_TRANSITIONS: dict[ReviewStatus, set[ReviewStatus]] = {
    ReviewStatus.DRAFT: {ReviewStatus.IN_REVIEW, ReviewStatus.REJECTED},
    ReviewStatus.IN_REVIEW: {
        ReviewStatus.APPROVED,
        ReviewStatus.CHANGES_REQUESTED,
        ReviewStatus.REJECTED,
    },
    ReviewStatus.CHANGES_REQUESTED: {ReviewStatus.IN_REVIEW, ReviewStatus.REJECTED},
    ReviewStatus.APPROVED: {ReviewStatus.PUBLISHED, ReviewStatus.CHANGES_REQUESTED},
    ReviewStatus.PUBLISHED: set(),
    ReviewStatus.REJECTED: {ReviewStatus.DRAFT},
}


def _require_bundle(container, report_id: str) -> ReportBundle:  # noqa: ANN001
    stored = container.store.get_report(report_id)
    if stored is None:
        raise NotFoundError(f"No report '{report_id}'.")
    if stored.bundle is None:
        raise ConflictError(
            "This report was loaded from storage as a snapshot and its live objects are "
            "no longer in memory. Use the JSON payload endpoint, or re-run verification.",
            details={"report_id": report_id},
        )
    return stored.bundle


def _to_detail(bundle: ReportBundle) -> ReportDetail:
    report = bundle.report
    panels = {p.verdict_id: p for p in bundle.evidence_panels}

    verdicts: list[VerdictOut] = []
    for verdict in report.verdicts:
        panel = panels.get(verdict.id)
        verdicts.append(
            VerdictOut(
                id=verdict.id,
                claim_id=verdict.claim_id,
                claim_text=verdict.claim_text,
                claim_locator=verdict.claim_locator,
                category=verdict.category.value,
                status=verdict.status,
                severity=verdict.severity,
                confidence=verdict.confidence,
                trusted_source=verdict.trusted_source.value if verdict.trusted_source else None,
                explanation=verdict.explanation,
                recommended_correction=verdict.recommended_correction,
                missing_evidence=list(verdict.missing_evidence),
                policy_notes=list(verdict.policy_notes),
                adjudicator=verdict.adjudicator,
                evidence=[
                    EvidenceOut(
                        record_id=item.record_id,
                        title=item.title,
                        excerpt=item.excerpt,
                        source_type=item.source_type.value,
                        source_label=item.source_label,
                        trust_level=item.trust_level.value,
                        trust_label=item.trust_label,
                        can_substantiate=item.can_substantiate,
                        locator=item.locator,
                        collection=item.collection,
                        retrieval_score=item.retrieval_score,
                        validity=item.validity,
                        in_force=item.in_force,
                    )
                    for item in (panel.items if panel else [])
                ],
            )
        )

    return ReportDetail(
        id=report.id,
        run_id=report.run_id,
        dealer_slug=report.scope.dealer_slug,
        dealer_name=report.scope.dealer_name,
        brand=report.scope.brand,
        document_title=report.document.title or "Untitled",
        content_type=report.document.content_type.value,
        generated_at=report.generated_at,
        engine_version=report.engine_version,
        review_status=report.review_status,
        summary=SummaryOut(**report.summary.model_dump()),
        verdicts=verdicts,
        findings=[
            FindingOut(
                id=f.id,
                type=f.type.value,
                severity=f.severity,
                title=f.title,
                description=f.description,
                recommendation=f.recommendation,
                locators=list(f.locators),
                quotes=list(f.quotes),
                hallucination_kind=(
                    f.hallucination_kind.value if f.hallucination_kind else None
                ),
                detector=f.detector,
            )
            for f in report.findings
        ],
        remediation=[
            RemediationItemOut(
                order=i.order,
                severity=i.severity,
                blocking=i.blocking,
                title=i.title,
                reason=i.reason,
                action=i.action,
                locators=list(i.locators),
            )
            for i in bundle.plan.items
        ],
        remediation_summary=bundle.plan.summary,
        blocking_count=bundle.plan.blocking_count,
        degradations=list(bundle.degradations),
    )


@router.get("", response_model=list[ReportSummary], summary="Search and filter reports")
def list_reports(
    principal: ReadPrincipal,
    container: ContainerDep,
    dealer_slug: Optional[str] = None,
    review_status: Optional[ReviewStatus] = None,
    q: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> list[ReportSummary]:
    reports = container.store.list_reports(
        dealer_slug=dealer_slug,
        review_status=review_status,
        query=q,
        limit=limit,
        offset=offset,
    )
    return [
        ReportSummary(
            id=r.id,
            run_id=r.run_id,
            document_id=r.document_id,
            dealer_slug=r.dealer_slug,
            title=r.title,
            truth_score=r.truth_score,
            review_status=r.review_status,
            created_at=r.created_at,
            version=r.version,
        )
        for r in reports
        if principal.can_access_dealer(r.dealer_slug)
    ]


@router.get("/{report_id}", response_model=ReportDetail, summary="Full report")
def get_report(
    report_id: str,
    principal: ReadPrincipal,
    container: ContainerDep,
    audit: AuditDep,
) -> ReportDetail:
    stored = container.store.get_report(report_id)
    if stored is None:
        raise NotFoundError(f"No report '{report_id}'.")
    resolve_scope(stored.dealer_slug, principal, container, audit)

    audit.record(
        action=AuditAction.REPORT_VIEWED,
        principal=principal,
        resource_type="report",
        resource_id=report_id,
        dealer_slug=stored.dealer_slug,
    )

    if stored.bundle is not None:
        return _to_detail(stored.bundle)
    raise ConflictError(
        "This report is available only as a stored JSON snapshot. Fetch "
        f"/reports/{report_id}/payload for the archived content."
    )


@router.get("/{report_id}/payload", summary="Archived JSON snapshot")
def get_payload(
    report_id: str,
    principal: ReadPrincipal,
    container: ContainerDep,
    audit: AuditDep,
) -> dict:
    """The immutable snapshot exactly as it was when the report was generated."""
    stored = container.store.get_report(report_id)
    if stored is None:
        raise NotFoundError(f"No report '{report_id}'.")
    resolve_scope(stored.dealer_slug, principal, container, audit)
    if stored.payload:
        return stored.payload
    if stored.bundle is not None:
        import json

        export = container.reporting.export(stored.bundle, ExportFormat.JSON)
        return json.loads(export.content.decode("utf-8"))
    raise NotFoundError("No stored payload for this report.")


@router.get("/{report_id}/history", response_model=list[ReportSummary], summary="Version history")
def report_history(
    report_id: str,
    principal: ReadPrincipal,
    container: ContainerDep,
    audit: AuditDep,
) -> list[ReportSummary]:
    stored = container.store.get_report(report_id)
    if stored is None:
        raise NotFoundError(f"No report '{report_id}'.")
    resolve_scope(stored.dealer_slug, principal, container, audit)

    return [
        ReportSummary(
            id=r.id,
            run_id=r.run_id,
            document_id=r.document_id,
            dealer_slug=r.dealer_slug,
            title=r.title,
            truth_score=r.truth_score,
            review_status=r.review_status,
            created_at=r.created_at,
            version=r.version,
        )
        for r in container.store.history_for_document(stored.document_id)
    ]


@router.get("/{report_id}/approvals", summary="Approval trail")
def approvals(
    report_id: str,
    principal: ReadPrincipal,
    container: ContainerDep,
    audit: AuditDep,
) -> list[dict]:
    stored = container.store.get_report(report_id)
    if stored is None:
        raise NotFoundError(f"No report '{report_id}'.")
    resolve_scope(stored.dealer_slug, principal, container, audit)
    return list(container.store.approval_history(report_id))


@router.post("/{report_id}/review", response_model=ReportSummary, summary="Advance the workflow")
def transition_review(
    report_id: str,
    payload: ReviewTransitionRequest,
    principal: ApprovePrincipal,
    container: ContainerDep,
    audit: AuditDep,
) -> ReportSummary:
    stored = container.store.get_report(report_id)
    if stored is None:
        raise NotFoundError(f"No report '{report_id}'.")
    resolve_scope(stored.dealer_slug, principal, container, audit)

    allowed = _ALLOWED_TRANSITIONS.get(stored.review_status, set())
    if payload.to_status not in allowed:
        raise ConflictError(
            f"Cannot move a report from {stored.review_status.value} to "
            f"{payload.to_status.value}.",
            details={"allowed": sorted(s.value for s in allowed)},
        )

    # Approving content that still carries unresolved critical claims would defeat the
    # purpose of the gate, so the workflow refuses it outright.
    if payload.to_status in (ReviewStatus.APPROVED, ReviewStatus.PUBLISHED):
        blockers = (
            stored.bundle.plan.blocking_count
            if stored.bundle is not None
            else (stored.payload.get("remediation_plan", {}) or {}).get("blocking_count", 0)
        )
        if blockers:
            raise ConflictError(
                f"This report has {blockers} unresolved blocking item(s). Resolve them and "
                "re-run verification before approving.",
                details={"blocking_count": blockers},
            )

    updated = container.store.transition_review(
        report_id,
        to_status=payload.to_status,
        actor_email=principal.email,
        actor_id=principal.user_id,
        comment=payload.comment,
    )
    audit.record(
        action=AuditAction.REVIEW_TRANSITIONED,
        principal=principal,
        resource_type="report",
        resource_id=report_id,
        dealer_slug=stored.dealer_slug,
        detail={"to": payload.to_status.value, "comment": payload.comment},
    )
    return ReportSummary(
        id=updated.id,
        run_id=updated.run_id,
        document_id=updated.document_id,
        dealer_slug=updated.dealer_slug,
        title=updated.title,
        truth_score=updated.truth_score,
        review_status=updated.review_status,
        created_at=updated.created_at,
        version=updated.version,
    )


@router.post("/{report_id}/export", summary="Download the report")
def export_report(
    report_id: str,
    payload: ExportRequestBody,
    principal: ExportPrincipal,
    container: ContainerDep,
    audit: AuditDep,
) -> Response:
    stored = container.store.get_report(report_id)
    if stored is None:
        raise NotFoundError(f"No report '{report_id}'.")
    resolve_scope(stored.dealer_slug, principal, container, audit)

    bundle = _require_bundle(container, report_id)
    export = container.reporting.export(
        bundle,
        payload.format,
        include_evidence=payload.include_evidence,
        include_passing_claims=payload.include_passing_claims,
    )
    audit.record(
        action=AuditAction.REPORT_EXPORTED,
        principal=principal,
        resource_type="report",
        resource_id=report_id,
        dealer_slug=stored.dealer_slug,
        detail={"format": payload.format.value, "bytes": len(export)},
    )
    return Response(
        content=export.content,
        media_type=export.media_type,
        headers={"Content-Disposition": f'attachment; filename="{export.filename}"'},
    )
