-- Automotive Truth Engine — full database schema
--
-- Paste this into the Supabase SQL Editor (or any psql session) to create the schema
-- in one step. It is the exact DDL Alembic applies, so a database created this way is
-- identical to one migrated with `alembic upgrade head` — including the row in
-- `alembic_version`, so later migrations apply cleanly on top.
--
-- It is safe to run once. Running it twice will error on the existing tables; that is
-- deliberate, because silently skipping would hide a half-applied schema.
--
-- REGENERATE after changing a migration:
--   cd backend && ATE_DATABASE_URL=postgresql+psycopg://u:p@localhost:5432/ate \
--     python3 -m alembic upgrade head --sql > alembic/schema.sql
--
-- Requires the pgvector extension, which Supabase, Neon and RDS all provide.

BEGIN;

CREATE TABLE alembic_version (
    version_num VARCHAR(32) NOT NULL, 
    CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)
);

-- Running upgrade  -> 0001

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE users (
    id VARCHAR(32) NOT NULL, 
    email VARCHAR(320) NOT NULL, 
    display_name VARCHAR(160) DEFAULT '' NOT NULL, 
    password_hash VARCHAR(255) NOT NULL, 
    role VARCHAR(32) DEFAULT 'VIEWER' NOT NULL, 
    dealer_scopes JSON DEFAULT '[]' NOT NULL, 
    is_active BOOLEAN DEFAULT true NOT NULL, 
    last_login_at TIMESTAMP WITH TIME ZONE, 
    created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    UNIQUE (email)
);

CREATE INDEX ix_users_email ON users (email);

CREATE TABLE documents (
    id VARCHAR(40) NOT NULL, 
    dealer_slug VARCHAR(64) NOT NULL, 
    title VARCHAR(512) DEFAULT '' NOT NULL, 
    content_type VARCHAR(48) NOT NULL, 
    source_format VARCHAR(16) NOT NULL, 
    source_uri VARCHAR(2048), 
    storage_key VARCHAR(512), 
    checksum VARCHAR(64) NOT NULL, 
    word_count INTEGER DEFAULT '0' NOT NULL, 
    raw_text TEXT NOT NULL, 
    blocks JSON DEFAULT '[]' NOT NULL, 
    uploaded_by VARCHAR(32), 
    created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(uploaded_by) REFERENCES users (id)
);

CREATE INDEX ix_documents_dealer_slug ON documents (dealer_slug);

CREATE INDEX ix_documents_checksum ON documents (checksum);

CREATE INDEX ix_documents_dealer_created ON documents (dealer_slug, created_at);

CREATE TABLE verification_runs (
    id VARCHAR(40) NOT NULL, 
    document_id VARCHAR(40) NOT NULL, 
    dealer_slug VARCHAR(64) NOT NULL, 
    content_type VARCHAR(48) NOT NULL, 
    status VARCHAR(24) DEFAULT 'QUEUED' NOT NULL, 
    progress FLOAT DEFAULT '0' NOT NULL, 
    stage_detail VARCHAR(512) DEFAULT '' NOT NULL, 
    requested_by VARCHAR(32), 
    started_at TIMESTAMP WITH TIME ZONE, 
    finished_at TIMESTAMP WITH TIME ZONE, 
    duration_seconds FLOAT, 
    error TEXT, 
    engine_version VARCHAR(32) DEFAULT '1.0.0' NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(document_id) REFERENCES documents (id), 
    FOREIGN KEY(requested_by) REFERENCES users (id)
);

CREATE INDEX ix_runs_dealer_status ON verification_runs (dealer_slug, status);

CREATE TABLE reports (
    id VARCHAR(40) NOT NULL, 
    run_id VARCHAR(40) NOT NULL, 
    document_id VARCHAR(40) NOT NULL, 
    dealer_slug VARCHAR(64) NOT NULL, 
    truth_score FLOAT DEFAULT '0' NOT NULL, 
    publication_recommendation TEXT DEFAULT '' NOT NULL, 
    review_status VARCHAR(24) DEFAULT 'DRAFT' NOT NULL, 
    total_claims INTEGER DEFAULT '0' NOT NULL, 
    verified_claims INTEGER DEFAULT '0' NOT NULL, 
    false_claims INTEGER DEFAULT '0' NOT NULL, 
    unsupported_claims INTEGER DEFAULT '0' NOT NULL, 
    ambiguous_claims INTEGER DEFAULT '0' NOT NULL, 
    outdated_claims INTEGER DEFAULT '0' NOT NULL, 
    needs_review_claims INTEGER DEFAULT '0' NOT NULL, 
    contradictions INTEGER DEFAULT '0' NOT NULL, 
    hallucinations INTEGER DEFAULT '0' NOT NULL, 
    critical_errors INTEGER DEFAULT '0' NOT NULL, 
    warnings INTEGER DEFAULT '0' NOT NULL, 
    payload JSON DEFAULT '{}' NOT NULL, 
    engine_version VARCHAR(32) DEFAULT '1.0.0' NOT NULL, 
    version INTEGER DEFAULT '1' NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(run_id) REFERENCES verification_runs (id), 
    FOREIGN KEY(document_id) REFERENCES documents (id)
);

CREATE INDEX ix_reports_dealer_slug ON reports (dealer_slug);

CREATE INDEX ix_reports_dealer_score ON reports (dealer_slug, truth_score);

CREATE INDEX ix_reports_review_status ON reports (review_status);

CREATE TABLE verdicts (
    id VARCHAR(40) NOT NULL, 
    report_id VARCHAR(40) NOT NULL, 
    claim_id VARCHAR(40) NOT NULL, 
    dealer_slug VARCHAR(64) NOT NULL, 
    claim_text TEXT NOT NULL, 
    claim_locator VARCHAR(512) DEFAULT '' NOT NULL, 
    category VARCHAR(48) NOT NULL, 
    status VARCHAR(24) NOT NULL, 
    severity VARCHAR(16) NOT NULL, 
    confidence FLOAT DEFAULT '0' NOT NULL, 
    trusted_source VARCHAR(48), 
    explanation TEXT NOT NULL, 
    recommended_correction TEXT, 
    evidence JSON DEFAULT '[]' NOT NULL, 
    missing_evidence JSON DEFAULT '[]' NOT NULL, 
    adjudicator VARCHAR(48) DEFAULT '' NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(report_id) REFERENCES reports (id)
);

CREATE INDEX ix_verdicts_claim_id ON verdicts (claim_id);

CREATE INDEX ix_verdicts_dealer_slug ON verdicts (dealer_slug);

CREATE INDEX ix_verdicts_report_status ON verdicts (report_id, status);

CREATE INDEX ix_verdicts_severity ON verdicts (severity);

CREATE TABLE findings (
    id VARCHAR(40) NOT NULL, 
    report_id VARCHAR(40) NOT NULL, 
    dealer_slug VARCHAR(64) NOT NULL, 
    type VARCHAR(40) NOT NULL, 
    severity VARCHAR(16) NOT NULL, 
    title VARCHAR(512) NOT NULL, 
    description TEXT NOT NULL, 
    recommendation TEXT NOT NULL, 
    locators JSON DEFAULT '[]' NOT NULL, 
    quotes JSON DEFAULT '[]' NOT NULL, 
    detector VARCHAR(64) DEFAULT '' NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(report_id) REFERENCES reports (id)
);

CREATE INDEX ix_findings_dealer_slug ON findings (dealer_slug);

CREATE INDEX ix_findings_report_type ON findings (report_id, type);

CREATE TABLE approval_events (
    id VARCHAR(32) NOT NULL, 
    report_id VARCHAR(40) NOT NULL, 
    from_status VARCHAR(24), 
    to_status VARCHAR(24) NOT NULL, 
    actor_id VARCHAR(32), 
    actor_email VARCHAR(320) DEFAULT '' NOT NULL, 
    comment TEXT DEFAULT '' NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(report_id) REFERENCES reports (id), 
    FOREIGN KEY(actor_id) REFERENCES users (id)
);

CREATE INDEX ix_approval_events_report_id ON approval_events (report_id);

CREATE TABLE audit_log (
    id VARCHAR(32) NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    actor_id VARCHAR(32), 
    actor_email VARCHAR(320) DEFAULT '' NOT NULL, 
    actor_role VARCHAR(32) DEFAULT '' NOT NULL, 
    action VARCHAR(96) NOT NULL, 
    resource_type VARCHAR(48) DEFAULT '' NOT NULL, 
    resource_id VARCHAR(64) DEFAULT '' NOT NULL, 
    dealer_slug VARCHAR(64), 
    outcome VARCHAR(16) DEFAULT 'allowed' NOT NULL, 
    detail JSON DEFAULT '{}' NOT NULL, 
    ip_address VARCHAR(64), 
    PRIMARY KEY (id)
);

CREATE INDEX ix_audit_log_created_at ON audit_log (created_at);

CREATE INDEX ix_audit_log_action ON audit_log (action);

CREATE INDEX ix_audit_actor_time ON audit_log (actor_id, created_at);

CREATE INDEX ix_audit_dealer_time ON audit_log (dealer_slug, created_at);

CREATE TABLE knowledge_sync_log (
    id VARCHAR(32) NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    actor_email VARCHAR(320) DEFAULT 'system' NOT NULL, 
    clients INTEGER DEFAULT '0' NOT NULL, 
    spec_packs INTEGER DEFAULT '0' NOT NULL, 
    records INTEGER DEFAULT '0' NOT NULL, 
    issues JSON DEFAULT '[]' NOT NULL, 
    succeeded BOOLEAN DEFAULT true NOT NULL, 
    PRIMARY KEY (id)
);

CREATE TABLE export_artifacts (
    id VARCHAR(32) NOT NULL, 
    report_id VARCHAR(40) NOT NULL, 
    format VARCHAR(8) NOT NULL, 
    filename VARCHAR(255) NOT NULL, 
    media_type VARCHAR(128) NOT NULL, 
    storage_key VARCHAR(512) NOT NULL, 
    size_bytes INTEGER DEFAULT '0' NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    CONSTRAINT uq_export_report_format UNIQUE (report_id, format), 
    FOREIGN KEY(report_id) REFERENCES reports (id)
);

CREATE INDEX ix_export_artifacts_report_id ON export_artifacts (report_id);

CREATE TABLE knowledge_vectors (
            record_id  TEXT PRIMARY KEY,
            tenant     TEXT,
            brand      TEXT,
            collection TEXT NOT NULL,
            embedding  vector(768) NOT NULL,
            metadata   JSONB NOT NULL DEFAULT '{}'::jsonb
        );

CREATE INDEX knowledge_vectors_tenant_idx ON knowledge_vectors (tenant, brand);

CREATE INDEX knowledge_vectors_embedding_idx ON knowledge_vectors USING hnsw (embedding vector_cosine_ops);

INSERT INTO alembic_version (version_num) VALUES ('0001') RETURNING alembic_version.version_num;

COMMIT;
