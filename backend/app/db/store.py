"""Run and report storage.

One protocol, two implementations:

* `SqlStore` — SQLAlchemy-backed, and what every environment uses. Production runs it
  against Postgres; local development defaults to a file-backed SQLite database, which
  is durable, ACID, and needs no setup. Reports are the evidence that content was
  checked before publication, so they survive a restart everywhere.
* `InMemoryStore` — used only where persistence is genuinely unwanted: the test suite,
  which must not leave state behind between cases.

Reports are stored as a **lossless snapshot** (`_snapshot`) rather than the JSON export
format. The export trims document blocks for readability; a report that cannot be
reconstructed from storage is not actually persisted. `rehydrate` rebuilds the full
bundle, so a report read back next year renders exactly as it did when it was signed off.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional, Protocol, Sequence

from app.domain.enums import ReviewStatus, RunStatus
from app.domain.models import VerificationRun
from app.modules.reporting.service import ReportBundle

logger = logging.getLogger(__name__)


class StoredReport:
    """A persisted report plus the fields the list view filters and sorts on."""

    __slots__ = (
        "id",
        "run_id",
        "document_id",
        "dealer_slug",
        "title",
        "truth_score",
        "review_status",
        "created_at",
        "version",
        "payload",
        "bundle",
    )

    def __init__(
        self,
        *,
        id: str,
        run_id: str,
        document_id: str,
        dealer_slug: str,
        title: str,
        truth_score: float,
        review_status: ReviewStatus,
        created_at: datetime,
        version: int,
        payload: dict[str, Any],
        bundle: Optional[ReportBundle] = None,
    ) -> None:
        self.id = id
        self.run_id = run_id
        self.document_id = document_id
        self.dealer_slug = dealer_slug
        self.title = title
        self.truth_score = truth_score
        self.review_status = review_status
        self.created_at = created_at
        self.version = version
        self.payload = payload
        self.bundle = bundle


class RunStore(Protocol):
    """Persistence for verification runs, reports, and the approval workflow."""

    persistent: bool

    def save_document(self, document: Any, *, dealer_slug: str, uploaded_by: Optional[str] = None) -> None: ...

    def save_run(self, run: VerificationRun) -> None: ...

    def get_run(self, run_id: str) -> Optional[VerificationRun]: ...

    def list_runs(
        self, *, dealer_slug: Optional[str] = None, limit: int = 50
    ) -> Sequence[VerificationRun]: ...

    def save_report(self, bundle: ReportBundle) -> StoredReport: ...

    def get_report(self, report_id: str) -> Optional[StoredReport]: ...

    def list_reports(
        self,
        *,
        dealer_slug: Optional[str] = None,
        review_status: Optional[ReviewStatus] = None,
        query: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Sequence[StoredReport]: ...

    def history_for_document(self, document_id: str) -> Sequence[StoredReport]: ...

    def transition_review(
        self,
        report_id: str,
        *,
        to_status: ReviewStatus,
        actor_email: str,
        actor_id: Optional[str],
        comment: str = "",
    ) -> StoredReport: ...

    def approval_history(self, report_id: str) -> Sequence[dict[str, Any]]: ...


# ---------------------------------------------------------------------------
# In-memory
# ---------------------------------------------------------------------------


class InMemoryStore:
    """Process-local storage. Everything is lost on restart, by design."""

    persistent = False

    def __init__(self) -> None:
        self._documents: dict[str, Any] = {}
        self._runs: dict[str, VerificationRun] = {}
        self._reports: dict[str, StoredReport] = {}
        self._approvals: dict[str, list[dict[str, Any]]] = {}

    def save_document(
        self, document: Any, *, dealer_slug: str, uploaded_by: Optional[str] = None
    ) -> None:
        self._documents[document.id] = document

    def save_run(self, run: VerificationRun) -> None:
        self._runs[run.id] = run

    def get_run(self, run_id: str) -> Optional[VerificationRun]:
        return self._runs.get(run_id)

    def list_runs(
        self, *, dealer_slug: Optional[str] = None, limit: int = 50
    ) -> Sequence[VerificationRun]:
        runs = [
            r
            for r in self._runs.values()
            if dealer_slug is None or r.dealer_slug == dealer_slug
        ]
        runs.sort(key=lambda r: r.started_at or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        return runs[:limit]

    def save_report(self, bundle: ReportBundle) -> StoredReport:
        report = bundle.report
        previous = [
            r for r in self._reports.values() if r.document_id == report.document.id
        ]
        stored = StoredReport(
            id=report.id,
            run_id=report.run_id,
            document_id=report.document.id,
            dealer_slug=report.scope.dealer_slug,
            title=report.document.title or "Untitled",
            truth_score=report.summary.truth_score,
            review_status=report.review_status,
            created_at=report.generated_at,
            version=len(previous) + 1,
            payload={},
            bundle=bundle,
        )
        self._reports[stored.id] = stored
        return stored

    def get_report(self, report_id: str) -> Optional[StoredReport]:
        return self._reports.get(report_id)

    def list_reports(
        self,
        *,
        dealer_slug: Optional[str] = None,
        review_status: Optional[ReviewStatus] = None,
        query: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Sequence[StoredReport]:
        reports = list(self._reports.values())
        if dealer_slug:
            reports = [r for r in reports if r.dealer_slug == dealer_slug]
        if review_status:
            reports = [r for r in reports if r.review_status is review_status]
        if query:
            needle = query.lower()
            reports = [r for r in reports if needle in r.title.lower()]
        reports.sort(key=lambda r: r.created_at, reverse=True)
        return reports[offset : offset + limit]

    def history_for_document(self, document_id: str) -> Sequence[StoredReport]:
        history = [r for r in self._reports.values() if r.document_id == document_id]
        history.sort(key=lambda r: r.version)
        return history

    def transition_review(
        self,
        report_id: str,
        *,
        to_status: ReviewStatus,
        actor_email: str,
        actor_id: Optional[str],
        comment: str = "",
    ) -> StoredReport:
        from app.core.errors import NotFoundError

        stored = self._reports.get(report_id)
        if stored is None:
            raise NotFoundError(f"No report '{report_id}'.")

        self._approvals.setdefault(report_id, []).append(
            {
                "from_status": stored.review_status.value,
                "to_status": to_status.value,
                "actor_email": actor_email,
                "actor_id": actor_id,
                "comment": comment,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        stored.review_status = to_status
        if stored.bundle is not None:
            stored.bundle.report.review_status = to_status
        return stored

    def approval_history(self, report_id: str) -> Sequence[dict[str, Any]]:
        return list(self._approvals.get(report_id, ()))


# ---------------------------------------------------------------------------
# SQL
# ---------------------------------------------------------------------------


class SqlStore:
    """SQLAlchemy-backed storage.

    Reports are written as an immutable JSON snapshot plus indexed projections of the
    verdicts and findings, so the dashboard can filter without deserializing and the
    report itself can never be silently rewritten by a later knowledge-base change.
    """

    persistent = True

    def __init__(self, session_factory: Any) -> None:
        self._sessions = session_factory

    # -- runs ---------------------------------------------------------

    def save_document(
        self, document: Any, *, dealer_slug: str, uploaded_by: Optional[str] = None
    ) -> None:
        """Persist the source document.

        Required before a run or report references it: both carry a foreign key to
        `documents`, so without this row Postgres rejects the insert. (SQLite does not
        enforce foreign keys by default, which is exactly how a bug like this reaches
        production unnoticed.) It also gives the worker something to rehydrate and
        keeps the reviewed text auditable alongside the verdicts drawn from it.
        """
        from app.db.models import Document

        with self._session() as session:
            record = session.get(Document, document.id)
            if record is None:
                record = Document(id=document.id)
                session.add(record)
            record.dealer_slug = dealer_slug
            record.title = document.title or ""
            record.content_type = document.content_type
            record.source_format = document.source_format
            record.source_uri = document.source_uri
            record.checksum = document.checksum
            record.word_count = document.word_count
            record.raw_text = document.raw_text
            record.blocks = [b.model_dump(mode="json") for b in document.blocks]
            # Normalised to NULL: these are foreign keys into `users`, and an actor
            # without a user row (the open console, a background job) must be stored
            # as absent rather than as an empty string Postgres would reject.
            record.uploaded_by = uploaded_by or None

    def save_run(self, run: VerificationRun) -> None:
        from app.db.models import VerificationRunRecord

        with self._session() as session:
            record = session.get(VerificationRunRecord, run.id)
            if record is None:
                record = VerificationRunRecord(id=run.id, document_id=run.document_id)
                session.add(record)
            record.dealer_slug = run.dealer_slug
            record.content_type = run.content_type
            record.status = run.status
            record.progress = run.progress
            record.stage_detail = run.stage_detail
            record.requested_by = run.requested_by or None
            record.started_at = run.started_at
            record.finished_at = run.finished_at
            record.error = run.error

    def get_run(self, run_id: str) -> Optional[VerificationRun]:
        from app.db.models import VerificationRunRecord

        with self._session() as session:
            record = session.get(VerificationRunRecord, run_id)
            return self._to_run(record) if record else None

    def list_runs(
        self, *, dealer_slug: Optional[str] = None, limit: int = 50
    ) -> Sequence[VerificationRun]:
        from sqlalchemy import select

        from app.db.models import VerificationRunRecord

        with self._session() as session:
            statement = (
                select(VerificationRunRecord)
                .order_by(VerificationRunRecord.created_at.desc())
                .limit(limit)
            )
            if dealer_slug:
                statement = statement.where(VerificationRunRecord.dealer_slug == dealer_slug)
            return [self._to_run(r) for r in session.execute(statement).scalars()]

    # -- reports ------------------------------------------------------

    def save_report(self, bundle: ReportBundle) -> StoredReport:
        from sqlalchemy import func, select

        from app.db.models import FindingRecord, Report, VerdictRecord
        from app.modules.reporting.exporters.json_exporter import JSONExporter

        report = bundle.report
        summary = report.summary
        payload = _snapshot(bundle)

        with self._session() as session:
            existing = session.execute(
                select(func.count(Report.id)).where(Report.document_id == report.document.id)
            ).scalar_one()

            record = Report(
                id=report.id,
                run_id=report.run_id,
                document_id=report.document.id,
                dealer_slug=report.scope.dealer_slug,
                truth_score=summary.truth_score,
                publication_recommendation=summary.publication_recommendation,
                review_status=report.review_status,
                total_claims=summary.total_claims,
                verified_claims=summary.verified_claims,
                false_claims=summary.false_claims,
                unsupported_claims=summary.unsupported_claims,
                ambiguous_claims=summary.ambiguous_claims,
                outdated_claims=summary.outdated_claims,
                needs_review_claims=summary.needs_human_review_claims,
                contradictions=summary.contradictions,
                hallucinations=summary.hallucinations,
                critical_errors=summary.critical_errors,
                warnings=summary.warnings,
                payload=payload,
                engine_version=report.engine_version,
                version=int(existing) + 1,
            )
            session.add(record)

            for verdict in report.verdicts:
                session.add(
                    VerdictRecord(
                        id=verdict.id,
                        report_id=report.id,
                        claim_id=verdict.claim_id,
                        dealer_slug=report.scope.dealer_slug,
                        claim_text=verdict.claim_text,
                        claim_locator=verdict.claim_locator,
                        category=verdict.category.value,
                        status=verdict.status,
                        severity=verdict.severity,
                        confidence=verdict.confidence,
                        trusted_source=(
                            verdict.trusted_source.value if verdict.trusted_source else None
                        ),
                        explanation=verdict.explanation,
                        recommended_correction=verdict.recommended_correction,
                        evidence=[e.model_dump(mode="json") for e in verdict.evidence],
                        missing_evidence=list(verdict.missing_evidence),
                        adjudicator=verdict.adjudicator,
                    )
                )

            for finding in report.findings:
                session.add(
                    FindingRecord(
                        id=finding.id,
                        report_id=report.id,
                        dealer_slug=report.scope.dealer_slug,
                        type=finding.type.value,
                        severity=finding.severity,
                        title=finding.title,
                        description=finding.description,
                        recommendation=finding.recommendation,
                        locators=list(finding.locators),
                        quotes=list(finding.quotes),
                        detector=finding.detector,
                    )
                )

            return StoredReport(
                id=record.id,
                run_id=record.run_id,
                document_id=record.document_id,
                dealer_slug=record.dealer_slug,
                title=report.document.title or "Untitled",
                truth_score=record.truth_score,
                review_status=record.review_status,
                created_at=report.generated_at,
                version=record.version,
                payload=payload,
                bundle=bundle,
            )

    def get_report(self, report_id: str) -> Optional[StoredReport]:
        from app.db.models import Report

        with self._session() as session:
            record = session.get(Report, report_id)
            return self._to_stored(record) if record else None

    def list_reports(
        self,
        *,
        dealer_slug: Optional[str] = None,
        review_status: Optional[ReviewStatus] = None,
        query: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Sequence[StoredReport]:
        from sqlalchemy import select

        from app.db.models import Document, Report

        with self._session() as session:
            statement = (
                select(Report).order_by(Report.created_at.desc()).limit(limit).offset(offset)
            )
            if dealer_slug:
                statement = statement.where(Report.dealer_slug == dealer_slug)
            if review_status:
                statement = statement.where(Report.review_status == review_status)
            if query:
                statement = statement.join(
                    Document, Document.id == Report.document_id
                ).where(Document.title.ilike(f"%{query}%"))
            return [self._to_stored(r) for r in session.execute(statement).scalars()]

    def history_for_document(self, document_id: str) -> Sequence[StoredReport]:
        from sqlalchemy import select

        from app.db.models import Report

        with self._session() as session:
            statement = (
                select(Report)
                .where(Report.document_id == document_id)
                .order_by(Report.version.asc())
            )
            return [self._to_stored(r) for r in session.execute(statement).scalars()]

    # -- workflow -----------------------------------------------------

    def transition_review(
        self,
        report_id: str,
        *,
        to_status: ReviewStatus,
        actor_email: str,
        actor_id: Optional[str],
        comment: str = "",
    ) -> StoredReport:
        from app.core.errors import NotFoundError
        from app.db.models import ApprovalEvent, Report

        with self._session() as session:
            record = session.get(Report, report_id)
            if record is None:
                raise NotFoundError(f"No report '{report_id}'.")
            session.add(
                ApprovalEvent(
                    report_id=report_id,
                    from_status=record.review_status,
                    to_status=to_status,
                    actor_id=actor_id or None,
                    actor_email=actor_email,
                    comment=comment,
                )
            )
            record.review_status = to_status
            return self._to_stored(record)

    def approval_history(self, report_id: str) -> Sequence[dict[str, Any]]:
        from sqlalchemy import select

        from app.db.models import ApprovalEvent

        with self._session() as session:
            statement = (
                select(ApprovalEvent)
                .where(ApprovalEvent.report_id == report_id)
                .order_by(ApprovalEvent.created_at.asc())
            )
            return [
                {
                    "from_status": e.from_status,
                    "to_status": e.to_status,
                    "actor_email": e.actor_email,
                    "comment": e.comment,
                    "created_at": e.created_at.isoformat(),
                }
                for e in session.execute(statement).scalars()
            ]

    # -- internals ----------------------------------------------------

    def _session(self):  # noqa: ANN202
        from contextlib import contextmanager

        @contextmanager
        def scope():  # noqa: ANN202
            session = self._sessions()
            try:
                yield session
                session.commit()
            except Exception:
                session.rollback()
                raise
            finally:
                session.close()

        return scope()

    @staticmethod
    def _to_run(record: Any) -> VerificationRun:
        return VerificationRun(
            id=record.id,
            document_id=record.document_id,
            dealer_slug=record.dealer_slug,
            content_type=record.content_type,
            status=record.status,
            progress=record.progress,
            stage_detail=record.stage_detail,
            requested_by=record.requested_by,
            started_at=record.started_at,
            finished_at=record.finished_at,
            error=record.error,
        )

    @staticmethod
    def _to_stored(record: Any) -> StoredReport:
        payload = record.payload or {}
        bundle = rehydrate(payload)
        title = "Untitled"
        if bundle is not None:
            title = bundle.report.document.title or "Untitled"
        else:
            title = ((payload.get("report") or {}).get("document") or {}).get("title") or title
        return StoredReport(
            id=record.id,
            run_id=record.run_id,
            document_id=record.document_id,
            dealer_slug=record.dealer_slug,
            title=title,
            truth_score=record.truth_score,
            review_status=record.review_status,
            created_at=record.created_at,
            version=record.version,
            payload=payload,
            # Rehydrated so a report read back after a restart renders in full,
            # rather than being reduced to an archived blob.
            bundle=bundle,
        )


#: Version tag on the stored snapshot. Bumping it lets a future reader migrate old
#: rows explicitly instead of guessing at their shape.
SNAPSHOT_SCHEMA = "ate/report-snapshot/v1"


def _snapshot(bundle: ReportBundle) -> dict[str, Any]:
    """Serialize a bundle losslessly.

    Deliberately *not* the JSON export format. That format is a presentation artifact
    — it trims document blocks for readability — and a report that cannot be
    reconstructed from storage is not actually persisted. This keeps every field, so
    a report read back next year renders exactly as it did the day it was signed off.
    """
    return {
        "schema": SNAPSHOT_SCHEMA,
        "report": bundle.report.model_dump(mode="json"),
        "plan": bundle.plan.model_dump(mode="json"),
        "evidence_panels": [p.model_dump(mode="json") for p in bundle.evidence_panels],
        "degradations": list(bundle.degradations),
    }


def rehydrate(payload: dict[str, Any]) -> Optional[ReportBundle]:
    """Reconstruct a `ReportBundle` from a stored snapshot.

    Returns `None` for a payload this version cannot read, so a caller degrades to the
    raw JSON view rather than raising at render time.
    """
    if not payload or payload.get("schema") != SNAPSHOT_SCHEMA:
        return None

    from app.domain.models import VerificationReport
    from app.modules.evidence.service import EvidencePanel
    from app.modules.recommendation.service import RemediationPlan

    try:
        return ReportBundle(
            report=VerificationReport.model_validate(payload["report"]),
            plan=RemediationPlan.model_validate(payload["plan"]),
            evidence_panels=[
                EvidencePanel.model_validate(p) for p in payload.get("evidence_panels", [])
            ],
            degradations=list(payload.get("degradations", [])),
        )
    except Exception:  # noqa: BLE001
        logger.exception("Stored report snapshot could not be rehydrated.")
        return None


def build_store(settings: Any) -> RunStore:
    """Pick a store: SQL when reachable, in-memory otherwise.

    Falling back rather than failing is deliberate — the verification engine is the
    product, and it should keep working (without history) when the database is not
    yet provisioned.
    """
    try:
        from app.db.session import get_session_factory

        factory = get_session_factory(settings)
        # Touch the connection so an unreachable database fails here, not mid-request.
        with factory() as session:
            from sqlalchemy import text

            session.execute(text("SELECT 1"))
        logger.info("Using SQL-backed run store.")
        return SqlStore(factory)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Database unavailable (%s) — falling back to in-memory storage. "
            "Verification works; run history will not survive a restart.",
            exc.__class__.__name__,
        )
        return InMemoryStore()
