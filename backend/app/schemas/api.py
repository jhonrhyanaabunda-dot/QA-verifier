"""API request and response schemas.

Kept separate from the domain model on purpose: the wire format is a product surface
with its own compatibility guarantees, and coupling it to internal types means every
refactor becomes a breaking API change.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import (
    ContentType,
    ExportFormat,
    ReviewStatus,
    RunStatus,
    Severity,
    SourceFormat,
    UserRole,
    VerificationStatus,
)


class APIModel(BaseModel):
    """Base for every wire schema.

    Enums are kept as enum members rather than coerced to strings: request payloads
    flow straight into services that dispatch on identity (`fmt is SourceFormat.PDF`),
    and a silently-stringified enum turns that into a confusing "unsupported format"
    at runtime. Serialization is unaffected — these are all `str`-backed enums, so
    JSON output is the plain value either way.
    """

    model_config = ConfigDict(extra="forbid")


# --- auth -------------------------------------------------------------------


class LoginRequest(APIModel):
    email: str
    password: str


class TokenResponse(APIModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in_seconds: int
    user: "UserSummary"


class RefreshRequest(APIModel):
    refresh_token: str


class UserSummary(APIModel):
    id: str
    email: str
    display_name: str
    role: UserRole
    dealer_scopes: list[str] = Field(default_factory=list)
    permissions: list[str] = Field(default_factory=list)


class CreateUserRequest(APIModel):
    email: str
    password: str = Field(min_length=12, description="Minimum 12 characters.")
    display_name: str = ""
    role: UserRole = UserRole.VIEWER
    dealer_scopes: list[str] = Field(default_factory=list)


# --- clients ----------------------------------------------------------------


class DealerSummary(APIModel):
    slug: str
    name: str
    brand: str
    dealer_group: Optional[str] = None
    website: Optional[str] = None
    status: str
    trust_level: str
    is_populated: bool
    intake_gaps: list[str] = Field(default_factory=list)
    record_count: int = 0


class DealerDetail(DealerSummary):
    city: Optional[str] = None
    state: Optional[str] = None
    phones: dict[str, str] = Field(default_factory=dict)
    departments: list[str] = Field(default_factory=list)
    inventory_count: int = 0
    lease_offer_count: int = 0
    finance_offer_count: int = 0
    approved_ctas: list[str] = Field(default_factory=list)
    qa_rule_count: int = 0
    spec_packs: list[str] = Field(default_factory=list)


# --- verification -----------------------------------------------------------


class VerifyTextRequest(APIModel):
    dealer_slug: str
    content: str = Field(min_length=1)
    content_type: ContentType = ContentType.OTHER
    source_format: Optional[SourceFormat] = None
    title: Optional[str] = None


class VerifyUrlRequest(APIModel):
    dealer_slug: str
    url: str
    content_type: ContentType = ContentType.OTHER
    render_javascript: bool = False


class RunSummary(APIModel):
    id: str
    document_id: str
    dealer_slug: str
    content_type: ContentType
    status: RunStatus
    progress: float
    stage_detail: str
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    duration_seconds: Optional[float] = None
    error: Optional[str] = None
    report_id: Optional[str] = None


class EvidenceOut(APIModel):
    record_id: str
    title: str
    excerpt: str
    source_type: str
    source_label: str
    trust_level: str
    trust_label: str
    can_substantiate: bool
    locator: str
    collection: str
    retrieval_score: float
    validity: str
    in_force: bool


class VerdictOut(APIModel):
    id: str
    claim_id: str
    claim_text: str
    claim_locator: str
    category: str
    status: VerificationStatus
    severity: Severity
    confidence: float
    trusted_source: Optional[str] = None
    explanation: str
    recommended_correction: Optional[str] = None
    missing_evidence: list[str] = Field(default_factory=list)
    policy_notes: list[str] = Field(default_factory=list)
    adjudicator: str
    evidence: list[EvidenceOut] = Field(default_factory=list)


class FindingOut(APIModel):
    id: str
    type: str
    severity: Severity
    title: str
    description: str
    recommendation: str
    locators: list[str] = Field(default_factory=list)
    quotes: list[str] = Field(default_factory=list)
    hallucination_kind: Optional[str] = None
    detector: str = ""


class RemediationItemOut(APIModel):
    order: int
    severity: Severity
    blocking: bool
    title: str
    reason: str
    action: str
    locators: list[str] = Field(default_factory=list)


class SummaryOut(APIModel):
    total_claims: int
    verified_claims: int
    false_claims: int
    unsupported_claims: int
    ambiguous_claims: int
    outdated_claims: int
    needs_human_review_claims: int
    contradictions: int
    hallucinations: int
    critical_errors: int
    warnings: int
    truth_score: float
    publication_recommendation: str
    coverage_ratio: float
    unverified_source_warning: Optional[str] = None


class ReportSummary(APIModel):
    id: str
    run_id: str
    document_id: str
    dealer_slug: str
    title: str
    truth_score: float
    review_status: ReviewStatus
    created_at: datetime
    version: int


class ReportDetail(APIModel):
    id: str
    run_id: str
    dealer_slug: str
    dealer_name: str
    brand: str
    document_title: str
    content_type: str
    generated_at: datetime
    engine_version: str
    review_status: ReviewStatus
    summary: SummaryOut
    verdicts: list[VerdictOut]
    findings: list[FindingOut]
    remediation: list[RemediationItemOut]
    remediation_summary: str
    blocking_count: int
    degradations: list[str] = Field(default_factory=list)


class ReviewTransitionRequest(APIModel):
    to_status: ReviewStatus
    comment: str = ""


class ExportRequestBody(APIModel):
    format: ExportFormat = ExportFormat.PDF
    include_evidence: bool = True
    include_passing_claims: bool = True


# --- admin ------------------------------------------------------------------


class HealthResponse(APIModel):
    status: str
    environment: str
    engine_version: str
    knowledge: dict[str, Any]
    retrieval: dict[str, Any]
    llm: dict[str, Any]
    storage_persistent: bool


class KnowledgeIssueOut(APIModel):
    path: str
    message: str
    fatal: bool


class AuditEntryOut(APIModel):
    created_at: datetime
    actor_email: str
    actor_role: str
    action: str
    resource_type: str
    resource_id: str
    dealer_slug: Optional[str] = None
    outcome: str
    detail: dict[str, Any] = Field(default_factory=dict)


TokenResponse.model_rebuild()
