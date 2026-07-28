"""Content ingestion and verification routes.

Verification executes **synchronously within the request**. That is a deliberate
serverless-correctness decision, not a simplification: on Vercel (and on Lambda, and on
Cloud Run with CPU throttling) the execution context is frozen the moment the response
is returned, so work handed to `BackgroundTasks` is silently killed part-way through.
A verification that appears to start and never finishes is the worst possible failure
for a publication gate.

Running inline is affordable because claims are adjudicated concurrently
(`VerificationEngine.verify_all`): a 60-claim page against an LLM completes in roughly
one round trip rather than sixty. `maxDuration` in `vercel.json` is sized against that
figure.

The run record is still written at each stage, so `GET /verification/runs/{id}` remains
the progress and history surface for clients that poll.
"""

from __future__ import annotations

from typing import Annotated, Optional

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile

from app.api.v1.deps import AuditDep, ContainerDep, client_ip, require, resolve_scope
from app.core.errors import NotFoundError
from app.core.security import Permission, Principal
from app.domain.enums import ContentType, RunStatus, SourceFormat
from app.modules.audit.service import AuditAction
from app.schemas.api import RunSummary, VerifyTextRequest, VerifyUrlRequest

router = APIRouter(prefix="/verification", tags=["verification"])

RunPrincipal = Annotated[Principal, Depends(require(Permission.VERIFICATION_RUN))]
ReadPrincipal = Annotated[Principal, Depends(require(Permission.VERIFICATION_READ))]


def _to_summary(run, duration: Optional[float] = None) -> RunSummary:  # noqa: ANN001
    return RunSummary(
        id=run.id,
        document_id=run.document_id,
        dealer_slug=run.dealer_slug,
        content_type=run.content_type,
        status=run.status,
        progress=round(run.progress, 4),
        stage_detail=run.stage_detail,
        started_at=run.started_at,
        finished_at=run.finished_at,
        duration_seconds=duration,
        error=run.error,
        report_id=run.report_id,
    )


def _execute(
    container,  # noqa: ANN001
    audit,  # noqa: ANN001
    principal: Principal,
    *,
    document,  # noqa: ANN001
    dealer_slug: str,
    run,  # noqa: ANN001
):  # noqa: ANN202
    """Run the pipeline inline and persist the outcome.

    Returns the completed run so the caller can respond with a terminal state instead
    of asking the client to poll for something that already finished.
    """
    result = container.pipeline.run_document(
        document=document,
        dealer_slug=dealer_slug,
        requested_by=principal.user_id,
        on_progress=container.store.save_run,
        run=run,
    )
    container.store.save_run(result.run)

    if result.succeeded and result.bundle is not None:
        stored = container.store.save_report(result.bundle)
        result.run.report_id = stored.id
        container.store.save_run(result.run)
        audit.record(
            action=AuditAction.VERIFICATION_COMPLETED,
            principal=principal,
            resource_type="report",
            resource_id=stored.id,
            dealer_slug=dealer_slug,
            detail={
                "truth_score": stored.truth_score,
                "claims": result.bundle.report.summary.total_claims,
                "blocking": result.bundle.plan.blocking_count,
            },
        )
    else:
        audit.record(
            action=AuditAction.VERIFICATION_FAILED,
            principal=principal,
            resource_type="run",
            resource_id=result.run.id,
            dealer_slug=dealer_slug,
            outcome="error",
            detail={"error": result.run.error},
        )

    return result


@router.post("/text", response_model=RunSummary, summary="Verify pasted content")
def verify_text(
    payload: VerifyTextRequest,
    principal: RunPrincipal,
    container: ContainerDep,
    audit: AuditDep,
    request: Request,
) -> RunSummary:
    resolve_scope(payload.dealer_slug, principal, container, audit)

    document = container.ingestion.ingest(
        payload.content,
        source_format=payload.source_format,
        content_type=payload.content_type,
        title=payload.title,
    )
    audit.record(
        action=AuditAction.CONTENT_UPLOADED,
        principal=principal,
        resource_type="document",
        resource_id=document.id,
        dealer_slug=payload.dealer_slug,
        detail={"source": "text", "words": document.word_count},
        ip_address=client_ip(request),
    )

    run = container.begin_run(
        document=document, dealer_slug=payload.dealer_slug, principal=principal
    )
    result = _execute(
        container, audit, principal,
        document=document, dealer_slug=payload.dealer_slug, run=run,
    )
    return _to_summary(result.run, result.duration_seconds)


@router.post("/upload", response_model=RunSummary, summary="Verify an uploaded file")
async def verify_upload(
    principal: RunPrincipal,
    container: ContainerDep,
    audit: AuditDep,
    request: Request,
    dealer_slug: Annotated[str, Form()],
    content_type: Annotated[ContentType, Form()] = ContentType.OTHER,
    file: UploadFile = File(...),
) -> RunSummary:
    resolve_scope(dealer_slug, principal, container, audit)

    raw = await file.read()
    document = container.ingestion.ingest(
        raw, filename=file.filename, content_type=content_type
    )
    audit.record(
        action=AuditAction.CONTENT_UPLOADED,
        principal=principal,
        resource_type="document",
        resource_id=document.id,
        dealer_slug=dealer_slug,
        detail={"source": "upload", "filename": file.filename, "bytes": len(raw)},
        ip_address=client_ip(request),
    )

    run = container.begin_run(document=document, dealer_slug=dealer_slug, principal=principal)
    result = _execute(
        container, audit, principal,
        document=document, dealer_slug=dealer_slug, run=run,
    )
    return _to_summary(result.run, result.duration_seconds)


@router.post("/url", response_model=RunSummary, summary="Verify a live page")
def verify_url(
    payload: VerifyUrlRequest,
    principal: RunPrincipal,
    container: ContainerDep,
    audit: AuditDep,
    request: Request,
) -> RunSummary:
    resolve_scope(payload.dealer_slug, principal, container, audit)

    document = container.ingestion.ingest_url(
        payload.url,
        content_type=payload.content_type,
        render_javascript=payload.render_javascript,
    )
    audit.record(
        action=AuditAction.CONTENT_UPLOADED,
        principal=principal,
        resource_type="document",
        resource_id=document.id,
        dealer_slug=payload.dealer_slug,
        detail={"source": "url", "url": payload.url},
        ip_address=client_ip(request),
    )

    run = container.begin_run(
        document=document, dealer_slug=payload.dealer_slug, principal=principal
    )
    result = _execute(
        container, audit, principal,
        document=document, dealer_slug=payload.dealer_slug, run=run,
    )
    return _to_summary(result.run, result.duration_seconds)


@router.get("/runs", response_model=list[RunSummary], summary="Recent verification runs")
def list_runs(
    principal: ReadPrincipal,
    container: ContainerDep,
    dealer_slug: Optional[str] = None,
    limit: int = 50,
) -> list[RunSummary]:
    runs = container.store.list_runs(dealer_slug=dealer_slug, limit=limit)
    return [_to_summary(r) for r in runs if principal.can_access_dealer(r.dealer_slug)]


@router.get("/runs/{run_id}", response_model=RunSummary, summary="Run status and progress")
def get_run(
    run_id: str,
    principal: ReadPrincipal,
    container: ContainerDep,
    audit: AuditDep,
) -> RunSummary:
    run = container.store.get_run(run_id)
    if run is None:
        raise NotFoundError(f"No verification run '{run_id}'.")
    resolve_scope(run.dealer_slug, principal, container, audit)
    return _to_summary(run)
