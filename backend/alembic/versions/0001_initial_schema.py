"""Initial schema.

Revision ID: 0001
Revises:
Create Date: 2026-07-28

Creates the full platform schema plus the pgvector extension and the knowledge vector
table. The vector table lives here rather than being created lazily at runtime so the
schema is reviewable and a deployment fails fast if the extension is unavailable.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

#: Must match ATE_EMBEDDING_DIM. Changing it requires a new migration and a reindex.
EMBEDDING_DIM = 768


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "users",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("email", sa.String(320), nullable=False, unique=True),
        sa.Column("display_name", sa.String(160), nullable=False, server_default=""),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("role", sa.String(32), nullable=False, server_default="VIEWER"),
        sa.Column("dealer_scopes", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_users_email", "users", ["email"])

    op.create_table(
        "documents",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("dealer_slug", sa.String(64), nullable=False),
        sa.Column("title", sa.String(512), nullable=False, server_default=""),
        sa.Column("content_type", sa.String(48), nullable=False),
        sa.Column("source_format", sa.String(16), nullable=False),
        sa.Column("source_uri", sa.String(2048), nullable=True),
        sa.Column("storage_key", sa.String(512), nullable=True),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("word_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("raw_text", sa.Text(), nullable=False),
        sa.Column("blocks", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("uploaded_by", sa.String(32), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_documents_dealer_slug", "documents", ["dealer_slug"])
    op.create_index("ix_documents_checksum", "documents", ["checksum"])
    op.create_index("ix_documents_dealer_created", "documents", ["dealer_slug", "created_at"])

    op.create_table(
        "verification_runs",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("document_id", sa.String(40), sa.ForeignKey("documents.id"), nullable=False),
        sa.Column("dealer_slug", sa.String(64), nullable=False),
        sa.Column("content_type", sa.String(48), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="QUEUED"),
        sa.Column("progress", sa.Float(), nullable=False, server_default="0"),
        sa.Column("stage_detail", sa.String(512), nullable=False, server_default=""),
        sa.Column("requested_by", sa.String(32), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_seconds", sa.Float(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("engine_version", sa.String(32), nullable=False, server_default="1.0.0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_runs_dealer_status", "verification_runs", ["dealer_slug", "status"])

    op.create_table(
        "reports",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("run_id", sa.String(40), sa.ForeignKey("verification_runs.id"), nullable=False),
        sa.Column("document_id", sa.String(40), sa.ForeignKey("documents.id"), nullable=False),
        sa.Column("dealer_slug", sa.String(64), nullable=False),
        sa.Column("truth_score", sa.Float(), nullable=False, server_default="0"),
        sa.Column("publication_recommendation", sa.Text(), nullable=False, server_default=""),
        sa.Column("review_status", sa.String(24), nullable=False, server_default="DRAFT"),
        sa.Column("total_claims", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("verified_claims", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("false_claims", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("unsupported_claims", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("ambiguous_claims", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("outdated_claims", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("needs_review_claims", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("contradictions", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("hallucinations", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("critical_errors", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("warnings", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("payload", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("engine_version", sa.String(32), nullable=False, server_default="1.0.0"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_reports_dealer_slug", "reports", ["dealer_slug"])
    op.create_index("ix_reports_dealer_score", "reports", ["dealer_slug", "truth_score"])
    op.create_index("ix_reports_review_status", "reports", ["review_status"])

    op.create_table(
        "verdicts",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("report_id", sa.String(40), sa.ForeignKey("reports.id"), nullable=False),
        sa.Column("claim_id", sa.String(40), nullable=False),
        sa.Column("dealer_slug", sa.String(64), nullable=False),
        sa.Column("claim_text", sa.Text(), nullable=False),
        sa.Column("claim_locator", sa.String(512), nullable=False, server_default=""),
        sa.Column("category", sa.String(48), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("severity", sa.String(16), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="0"),
        sa.Column("trusted_source", sa.String(48), nullable=True),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("recommended_correction", sa.Text(), nullable=True),
        sa.Column("evidence", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("missing_evidence", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("adjudicator", sa.String(48), nullable=False, server_default=""),
    )
    op.create_index("ix_verdicts_claim_id", "verdicts", ["claim_id"])
    op.create_index("ix_verdicts_dealer_slug", "verdicts", ["dealer_slug"])
    op.create_index("ix_verdicts_report_status", "verdicts", ["report_id", "status"])
    op.create_index("ix_verdicts_severity", "verdicts", ["severity"])

    op.create_table(
        "findings",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("report_id", sa.String(40), sa.ForeignKey("reports.id"), nullable=False),
        sa.Column("dealer_slug", sa.String(64), nullable=False),
        sa.Column("type", sa.String(40), nullable=False),
        sa.Column("severity", sa.String(16), nullable=False),
        sa.Column("title", sa.String(512), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("recommendation", sa.Text(), nullable=False),
        sa.Column("locators", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("quotes", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("detector", sa.String(64), nullable=False, server_default=""),
    )
    op.create_index("ix_findings_dealer_slug", "findings", ["dealer_slug"])
    op.create_index("ix_findings_report_type", "findings", ["report_id", "type"])

    op.create_table(
        "approval_events",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("report_id", sa.String(40), sa.ForeignKey("reports.id"), nullable=False),
        sa.Column("from_status", sa.String(24), nullable=True),
        sa.Column("to_status", sa.String(24), nullable=False),
        sa.Column("actor_id", sa.String(32), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("actor_email", sa.String(320), nullable=False, server_default=""),
        sa.Column("comment", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_approval_events_report_id", "approval_events", ["report_id"])

    op.create_table(
        "audit_log",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_id", sa.String(32), nullable=True),
        sa.Column("actor_email", sa.String(320), nullable=False, server_default=""),
        sa.Column("actor_role", sa.String(32), nullable=False, server_default=""),
        sa.Column("action", sa.String(96), nullable=False),
        sa.Column("resource_type", sa.String(48), nullable=False, server_default=""),
        sa.Column("resource_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("dealer_slug", sa.String(64), nullable=True),
        sa.Column("outcome", sa.String(16), nullable=False, server_default="allowed"),
        sa.Column("detail", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("ip_address", sa.String(64), nullable=True),
    )
    op.create_index("ix_audit_log_created_at", "audit_log", ["created_at"])
    op.create_index("ix_audit_log_action", "audit_log", ["action"])
    op.create_index("ix_audit_actor_time", "audit_log", ["actor_id", "created_at"])
    op.create_index("ix_audit_dealer_time", "audit_log", ["dealer_slug", "created_at"])

    op.create_table(
        "knowledge_sync_log",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_email", sa.String(320), nullable=False, server_default="system"),
        sa.Column("clients", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("spec_packs", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("records", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("issues", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("succeeded", sa.Boolean(), nullable=False, server_default=sa.true()),
    )

    op.create_table(
        "export_artifacts",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("report_id", sa.String(40), sa.ForeignKey("reports.id"), nullable=False),
        sa.Column("format", sa.String(8), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("media_type", sa.String(128), nullable=False),
        sa.Column("storage_key", sa.String(512), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("report_id", "format", name="uq_export_report_format"),
    )
    op.create_index("ix_export_artifacts_report_id", "export_artifacts", ["report_id"])

    # --- knowledge vectors -------------------------------------------------
    op.execute(
        f"""
        CREATE TABLE knowledge_vectors (
            record_id  TEXT PRIMARY KEY,
            tenant     TEXT,
            brand      TEXT,
            collection TEXT NOT NULL,
            embedding  vector({EMBEDDING_DIM}) NOT NULL,
            metadata   JSONB NOT NULL DEFAULT '{{}}'::jsonb
        )
        """
    )
    # Tenant is on nearly every query, so it leads the composite index.
    op.execute("CREATE INDEX knowledge_vectors_tenant_idx ON knowledge_vectors (tenant, brand)")
    op.execute(
        "CREATE INDEX knowledge_vectors_embedding_idx ON knowledge_vectors "
        "USING hnsw (embedding vector_cosine_ops)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS knowledge_vectors")
    op.drop_table("export_artifacts")
    op.drop_table("knowledge_sync_log")
    op.drop_table("audit_log")
    op.drop_table("approval_events")
    op.drop_table("findings")
    op.drop_table("verdicts")
    op.drop_table("reports")
    op.drop_table("verification_runs")
    op.drop_table("documents")
    op.drop_table("users")
