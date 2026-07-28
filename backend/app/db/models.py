"""Persistence model.

SQLAlchemy 2.0 declarative mapping. Deliberately separate from the domain model in
`app/domain/models.py`: the domain describes verification, the database describes
storage, and letting the two diverge is what keeps a schema migration from forcing a
change to the verification engine.

Two design notes worth stating explicitly:

* **Reports are stored as an immutable JSON snapshot** alongside indexed columns. A
  verification report is a point-in-time judgement; if the knowledge base is corrected
  next week, last week's report must still read exactly as it did when someone signed
  off on it. Regenerating it from live data would silently rewrite history.
* **`dealer_slug` is on every row that could hold client data**, so tenancy is
  enforceable with a WHERE clause and auditable with a single query.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.domain.enums import (
    ContentType,
    ReviewStatus,
    RunStatus,
    Severity,
    SourceFormat,
    UserRole,
    VerificationStatus,
)

logger = logging.getLogger(__name__)


def _uuid() -> str:
    return uuid.uuid4().hex


class EnumText(TypeDecorator):
    """A VARCHAR column that reads back as the enum it is declared to be.

    The enums here subclass `str`, so writing them to a plain `String` column works —
    and reading them back yields a bare string. Anything doing `status.value` or
    `status is ReviewStatus.APPROVED` then breaks, but *only* against a real database,
    since nothing that stays in memory round-trips through a column. Converting at the
    type boundary makes the mapped annotation true on both directions of the wire.

    The stored representation is unchanged (the enum's `.value`), so this carries no
    migration. `SQLAlchemy.Enum` is deliberately not used: it creates a native
    `CREATE TYPE` on Postgres, which turns adding a category into a DDL migration.
    """

    impl = String
    cache_ok = True

    def __init__(self, enum_cls: type[Enum], length: int) -> None:
        super().__init__(length=length)
        self._enum = enum_cls

    def process_bind_param(self, value: Any, dialect: Any) -> Optional[str]:
        if value is None:
            return None
        return value.value if isinstance(value, Enum) else str(value)

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        if value is None:
            return None
        try:
            return self._enum(value)
        except ValueError:
            # A value this build does not know — most likely a row written by a newer
            # deployment mid-rollout. Returning the raw string keeps one unfamiliar row
            # from taking down a whole listing; the log line is how it gets noticed.
            logger.warning("Unknown %s value in database: %r", self._enum.__name__, value)
            return value


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """Declarative base with JSON portability across Postgres and SQLite."""

    type_annotation_map = {dict[str, Any]: JSON, list[Any]: JSON}


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------


class User(Base, TimestampMixin):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(160), default="")
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[UserRole] = mapped_column(EnumText(UserRole, 32), default=UserRole.VIEWER)
    #: Empty list means "every dealership this role allows".
    dealer_scopes: Mapped[list[Any]] = mapped_column(JSON, default=list)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_login_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


# ---------------------------------------------------------------------------
# Content and runs
# ---------------------------------------------------------------------------


class Document(Base, TimestampMixin):
    __tablename__ = "documents"
    __table_args__ = (Index("ix_documents_dealer_created", "dealer_slug", "created_at"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    dealer_slug: Mapped[str] = mapped_column(String(64), index=True)
    title: Mapped[str] = mapped_column(String(512), default="")
    content_type: Mapped[ContentType] = mapped_column(
        EnumText(ContentType, 48), default=ContentType.OTHER
    )
    source_format: Mapped[SourceFormat] = mapped_column(EnumText(SourceFormat, 16))
    source_uri: Mapped[Optional[str]] = mapped_column(String(2048), nullable=True)
    #: Object-storage key when the original upload is retained.
    storage_key: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    checksum: Mapped[str] = mapped_column(String(64), index=True)
    word_count: Mapped[int] = mapped_column(Integer, default=0)
    raw_text: Mapped[str] = mapped_column(Text)
    blocks: Mapped[list[Any]] = mapped_column(JSON, default=list)
    uploaded_by: Mapped[Optional[str]] = mapped_column(
        String(32), ForeignKey("users.id"), nullable=True
    )

    runs: Mapped[list["VerificationRunRecord"]] = relationship(back_populates="document")


class VerificationRunRecord(Base, TimestampMixin):
    __tablename__ = "verification_runs"
    __table_args__ = (Index("ix_runs_dealer_status", "dealer_slug", "status"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    document_id: Mapped[str] = mapped_column(String(40), ForeignKey("documents.id"))
    dealer_slug: Mapped[str] = mapped_column(String(64), index=True)
    content_type: Mapped[ContentType] = mapped_column(EnumText(ContentType, 48))
    status: Mapped[RunStatus] = mapped_column(EnumText(RunStatus, 24), default=RunStatus.QUEUED)
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    stage_detail: Mapped[str] = mapped_column(String(512), default="")
    requested_by: Mapped[Optional[str]] = mapped_column(
        String(32), ForeignKey("users.id"), nullable=True
    )
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    engine_version: Mapped[str] = mapped_column(String(32), default="1.0.0")

    document: Mapped[Document] = relationship(back_populates="runs")
    report: Mapped[Optional["Report"]] = relationship(
        back_populates="run", uselist=False
    )


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------


class Report(Base, TimestampMixin):
    __tablename__ = "reports"
    __table_args__ = (
        Index("ix_reports_dealer_score", "dealer_slug", "truth_score"),
        Index("ix_reports_review_status", "review_status"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(40), ForeignKey("verification_runs.id"))
    document_id: Mapped[str] = mapped_column(String(40), ForeignKey("documents.id"))
    dealer_slug: Mapped[str] = mapped_column(String(64), index=True)

    truth_score: Mapped[float] = mapped_column(Float, default=0.0)
    publication_recommendation: Mapped[str] = mapped_column(Text, default="")
    review_status: Mapped[ReviewStatus] = mapped_column(
        EnumText(ReviewStatus, 24), default=ReviewStatus.DRAFT
    )

    total_claims: Mapped[int] = mapped_column(Integer, default=0)
    verified_claims: Mapped[int] = mapped_column(Integer, default=0)
    false_claims: Mapped[int] = mapped_column(Integer, default=0)
    unsupported_claims: Mapped[int] = mapped_column(Integer, default=0)
    ambiguous_claims: Mapped[int] = mapped_column(Integer, default=0)
    outdated_claims: Mapped[int] = mapped_column(Integer, default=0)
    needs_review_claims: Mapped[int] = mapped_column(Integer, default=0)
    contradictions: Mapped[int] = mapped_column(Integer, default=0)
    hallucinations: Mapped[int] = mapped_column(Integer, default=0)
    critical_errors: Mapped[int] = mapped_column(Integer, default=0)
    warnings: Mapped[int] = mapped_column(Integer, default=0)

    #: The immutable snapshot. Everything the report showed, exactly as it showed it.
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    engine_version: Mapped[str] = mapped_column(String(32), default="1.0.0")
    #: Increments when the same document is re-verified, for version history.
    version: Mapped[int] = mapped_column(Integer, default=1)

    run: Mapped[VerificationRunRecord] = relationship(back_populates="report")
    verdicts: Mapped[list["VerdictRecord"]] = relationship(
        back_populates="report", cascade="all, delete-orphan"
    )
    findings: Mapped[list["FindingRecord"]] = relationship(
        back_populates="report", cascade="all, delete-orphan"
    )
    approvals: Mapped[list["ApprovalEvent"]] = relationship(back_populates="report")


class VerdictRecord(Base):
    """Indexed projection of a verdict, for filtering and search.

    The authoritative copy lives inside `Report.payload`; these rows exist so the
    dashboard can filter thousands of claims by status, severity, or category without
    deserializing every report.
    """

    __tablename__ = "verdicts"
    __table_args__ = (
        Index("ix_verdicts_report_status", "report_id", "status"),
        Index("ix_verdicts_severity", "severity"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    report_id: Mapped[str] = mapped_column(String(40), ForeignKey("reports.id"))
    claim_id: Mapped[str] = mapped_column(String(40), index=True)
    dealer_slug: Mapped[str] = mapped_column(String(64), index=True)
    claim_text: Mapped[str] = mapped_column(Text)
    claim_locator: Mapped[str] = mapped_column(String(512), default="")
    category: Mapped[str] = mapped_column(String(48))
    status: Mapped[VerificationStatus] = mapped_column(EnumText(VerificationStatus, 24))
    severity: Mapped[Severity] = mapped_column(EnumText(Severity, 16))
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    trusted_source: Mapped[Optional[str]] = mapped_column(String(48), nullable=True)
    explanation: Mapped[str] = mapped_column(Text)
    recommended_correction: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    evidence: Mapped[list[Any]] = mapped_column(JSON, default=list)
    missing_evidence: Mapped[list[Any]] = mapped_column(JSON, default=list)
    adjudicator: Mapped[str] = mapped_column(String(48), default="")

    report: Mapped[Report] = relationship(back_populates="verdicts")


class FindingRecord(Base):
    __tablename__ = "findings"
    __table_args__ = (Index("ix_findings_report_type", "report_id", "type"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    report_id: Mapped[str] = mapped_column(String(40), ForeignKey("reports.id"))
    dealer_slug: Mapped[str] = mapped_column(String(64), index=True)
    type: Mapped[str] = mapped_column(String(40))
    severity: Mapped[Severity] = mapped_column(EnumText(Severity, 16))
    title: Mapped[str] = mapped_column(String(512))
    description: Mapped[str] = mapped_column(Text)
    recommendation: Mapped[str] = mapped_column(Text)
    locators: Mapped[list[Any]] = mapped_column(JSON, default=list)
    quotes: Mapped[list[Any]] = mapped_column(JSON, default=list)
    detector: Mapped[str] = mapped_column(String(64), default="")

    report: Mapped[Report] = relationship(back_populates="findings")


# ---------------------------------------------------------------------------
# Workflow and audit
# ---------------------------------------------------------------------------


class ApprovalEvent(Base):
    """One step in the approval workflow. Append-only."""

    __tablename__ = "approval_events"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    report_id: Mapped[str] = mapped_column(String(40), ForeignKey("reports.id"), index=True)
    from_status: Mapped[Optional[ReviewStatus]] = mapped_column(
        EnumText(ReviewStatus, 24), nullable=True
    )
    to_status: Mapped[ReviewStatus] = mapped_column(EnumText(ReviewStatus, 24))
    actor_id: Mapped[Optional[str]] = mapped_column(
        String(32), ForeignKey("users.id"), nullable=True
    )
    actor_email: Mapped[str] = mapped_column(String(320), default="")
    comment: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    report: Mapped[Report] = relationship(back_populates="approvals")


class AuditLog(Base):
    """Append-only record of every consequential action.

    Includes the outcome so a denied action is as visible as a permitted one — an
    audit log that only records successes cannot answer "who tried?".
    """

    __tablename__ = "audit_log"
    __table_args__ = (
        Index("ix_audit_actor_time", "actor_id", "created_at"),
        Index("ix_audit_dealer_time", "dealer_slug", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
    actor_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    actor_email: Mapped[str] = mapped_column(String(320), default="")
    actor_role: Mapped[str] = mapped_column(String(32), default="")
    action: Mapped[str] = mapped_column(String(96), index=True)
    resource_type: Mapped[str] = mapped_column(String(48), default="")
    resource_id: Mapped[str] = mapped_column(String(64), default="")
    dealer_slug: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    outcome: Mapped[str] = mapped_column(String(16), default="allowed")
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    ip_address: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)


class KnowledgeSyncLog(Base):
    """Every knowledge-base reindex, so a verdict can be traced to the data behind it."""

    __tablename__ = "knowledge_sync_log"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    actor_email: Mapped[str] = mapped_column(String(320), default="system")
    clients: Mapped[int] = mapped_column(Integer, default=0)
    spec_packs: Mapped[int] = mapped_column(Integer, default=0)
    records: Mapped[int] = mapped_column(Integer, default=0)
    issues: Mapped[list[Any]] = mapped_column(JSON, default=list)
    succeeded: Mapped[bool] = mapped_column(Boolean, default=True)


class ExportArtifact(Base):
    """A generated export, retained so a shared link keeps resolving to the same file."""

    __tablename__ = "export_artifacts"
    __table_args__ = (UniqueConstraint("report_id", "format", name="uq_export_report_format"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    report_id: Mapped[str] = mapped_column(String(40), ForeignKey("reports.id"), index=True)
    format: Mapped[str] = mapped_column(String(8))
    filename: Mapped[str] = mapped_column(String(255))
    media_type: Mapped[str] = mapped_column(String(128))
    storage_key: Mapped[str] = mapped_column(String(512))
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
