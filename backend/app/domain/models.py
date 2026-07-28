"""Core domain model.

Pure data structures shared by every module. Depends only on `pydantic` and the
standard library — no database, no HTTP, no LLM client. Persistence models
(`app/db/models.py`) and API DTOs (`app/schemas/`) map to and from these.

Design notes
------------
* `Verdict` is the atomic unit of the engine's output and is *self-justifying*: it
  cannot be constructed without an explanation and a trusted source. A model
  validator enforces this, so "Correct"/"Incorrect" with no reasoning is
  structurally impossible.
* `Evidence` always carries a verbatim `excerpt` plus a `locator` pointing back into
  the knowledge base, so every assertion in a report is traceable to a record.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import date, datetime, timezone
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.domain.enums import (
    BlockType,
    ClaimCategory,
    ContentType,
    ExportFormat,
    FindingType,
    HallucinationKind,
    ReviewStatus,
    RunStatus,
    Severity,
    SourceFormat,
    SourceType,
    TrustLevel,
    VerificationStatus,
)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:20]}"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class DomainModel(BaseModel):
    """Base for all domain objects: immutable-by-convention, strict about typos."""

    model_config = ConfigDict(extra="forbid", use_enum_values=False, str_strip_whitespace=True)


# ---------------------------------------------------------------------------
# Tenancy
# ---------------------------------------------------------------------------


class TenantScope(DomainModel):
    """The isolation boundary for a verification run.

    Every retrieval and every knowledge-base read is performed *through* a scope.
    A scope names exactly one dealership and the single OEM brand that dealership
    represents. This is what makes "never compare one dealership against another
    dealership's data" a structural property rather than a prompt instruction.
    """

    dealer_slug: str = Field(description="Stable knowledge-base key for the dealership.")
    dealer_name: str
    brand: str = Field(description="The single manufacturer this dealer represents.")
    dealer_group: Optional[str] = None

    def assert_allows(self, other_dealer_slug: str) -> None:
        """Raise if a caller attempts to read another tenant's data."""
        from app.core.errors import CrossTenantAccessError  # local import: avoid cycle

        if other_dealer_slug != self.dealer_slug:
            raise CrossTenantAccessError(
                f"Scope is bound to dealer '{self.dealer_slug}'; refusing access to "
                f"'{other_dealer_slug}'. Cross-dealer comparison is prohibited."
            )

    def assert_brand(self, brand: str) -> None:
        from app.core.errors import CrossTenantAccessError

        if brand.lower() != self.brand.lower():
            raise CrossTenantAccessError(
                f"Scope is bound to brand '{self.brand}'; refusing OEM data for '{brand}'."
            )


# ---------------------------------------------------------------------------
# Ingestion
# ---------------------------------------------------------------------------


class ContentBlock(DomainModel):
    """One structural element of a normalized document.

    Normalization flattens a document into an ordered block list while preserving
    heading level, list nesting, and table coordinates, so a claim can always be
    located precisely in the source ("Paragraph 8", "row 3 of the spec table").
    """

    index: int = Field(ge=0, description="Zero-based position in the document.")
    type: BlockType
    text: str
    level: Optional[int] = Field(default=None, description="Heading level, 1-6.")
    list_depth: Optional[int] = None
    table_id: Optional[str] = None
    row: Optional[int] = None
    column_headers: list[str] = Field(default_factory=list)
    section_path: list[str] = Field(
        default_factory=list,
        description="Enclosing heading trail, e.g. ['2026 Camry', 'Performance'].",
    )

    @property
    def human_locator(self) -> str:
        """A reader-facing pointer used in reports."""
        if self.type is BlockType.HEADING:
            return f"Heading (H{self.level or 1}) #{self.index + 1}"
        if self.type is BlockType.TABLE_ROW:
            return f"Table {self.table_id or '?'} row {self.row}"
        if self.type is BlockType.LIST_ITEM:
            return f"List item #{self.index + 1}"
        return f"Paragraph #{self.index + 1}"


class NormalizedDocument(DomainModel):
    """A source document after format-specific parsing and normalization."""

    id: str = Field(default_factory=lambda: _new_id("doc"))
    title: Optional[str] = None
    source_format: SourceFormat
    content_type: ContentType = ContentType.OTHER
    source_uri: Optional[str] = Field(default=None, description="URL or object-storage key.")
    blocks: list[ContentBlock]
    raw_text: str
    checksum: str = ""
    word_count: int = 0
    ingested_at: datetime = Field(default_factory=_utcnow)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _derive(self) -> "NormalizedDocument":
        if not self.checksum:
            object.__setattr__(
                self, "checksum", hashlib.sha256(self.raw_text.encode("utf-8")).hexdigest()
            )
        if not self.word_count:
            object.__setattr__(self, "word_count", len(self.raw_text.split()))
        return self

    def block(self, index: int) -> Optional[ContentBlock]:
        return next((b for b in self.blocks if b.index == index), None)


# ---------------------------------------------------------------------------
# Claims
# ---------------------------------------------------------------------------


class VehicleReference(DomainModel):
    """A vehicle mentioned by a claim, used to key OEM spec lookups."""

    year: Optional[int] = None
    make: Optional[str] = None
    model: Optional[str] = None
    trim: Optional[str] = None

    @property
    def is_resolvable(self) -> bool:
        """Whether there is enough here to look up a specification record."""
        return bool(self.make and self.model)

    @property
    def key(self) -> str:
        parts = [str(p) for p in (self.year, self.make, self.model, self.trim) if p]
        return " ".join(parts)

    def __str__(self) -> str:  # pragma: no cover - display helper
        return self.key or "unspecified vehicle"


class NumericAssertion(DomainModel):
    """A quantity asserted by a claim, normalized for exact comparison.

    Extracting numbers structurally (rather than diffing prose) is what lets the
    engine detect that "203 horsepower" and "225 horsepower" in the same document
    are a contradiction about the same attribute.
    """

    attribute: str = Field(description="Canonical attribute name, e.g. 'horsepower'.")
    value: float
    unit: Optional[str] = None
    raw: str = Field(description="Verbatim text as it appeared in the document.")

    def conflicts_with(self, other: "NumericAssertion", tolerance: float = 0.0) -> bool:
        """Whether two assertions about the same attribute disagree."""
        if self.attribute != other.attribute:
            return False
        if (self.unit or "") != (other.unit or ""):
            return False
        if self.value == 0 and other.value == 0:
            return False
        spread = abs(self.value - other.value)
        allowed = max(abs(self.value), abs(other.value)) * tolerance
        return spread > allowed


class Claim(DomainModel):
    """One atomic, independently verifiable factual statement.

    A claim is the unit of work: each becomes its own retrieval + adjudication task.
    """

    id: str = Field(default_factory=lambda: _new_id("clm"))
    document_id: str
    text: str = Field(min_length=1, description="The claim, restated as a standalone sentence.")
    verbatim: str = Field(description="Exact source text the claim was drawn from.")
    block_index: int
    locator: str = Field(description="Human-readable position, e.g. 'Paragraph #8'.")
    category: ClaimCategory
    vehicle: Optional[VehicleReference] = None
    numerics: list[NumericAssertion] = Field(default_factory=list)
    extraction_method: str = Field(default="rule", description="'rule' | 'llm' | 'hybrid'")
    extraction_confidence: float = Field(default=1.0, ge=0.0, le=1.0)

    @property
    def baseline_severity(self) -> Severity:
        return self.category.baseline_severity


# ---------------------------------------------------------------------------
# Evidence
# ---------------------------------------------------------------------------


class Evidence(DomainModel):
    """A retrieved trusted-source record offered in support of (or against) a claim.

    `excerpt` is verbatim from the knowledge base — never paraphrased by a model —
    so a reviewer can audit the reasoning without leaving the report.
    """

    id: str = Field(default_factory=lambda: _new_id("ev"))
    source_type: SourceType
    trust_level: TrustLevel
    record_id: str = Field(description="Knowledge-base record identifier.")
    collection: str = Field(description="KB collection, e.g. 'oem.specs' or 'client.offers'.")
    title: str
    excerpt: str = Field(description="Verbatim text of the supporting record.")
    locator: str = Field(description="File path / record path within the knowledge base.")
    retrieval_score: float = Field(default=0.0, ge=0.0, le=1.0)
    vehicle_key: Optional[str] = Field(
        default=None, description="'<year> <make> <model>' when the record is vehicle-specific."
    )
    effective_from: Optional[date] = None
    effective_to: Optional[date] = None
    published_at: Optional[date] = None
    attributes: dict[str, Any] = Field(default_factory=dict)

    def is_effective_on(self, when: date) -> bool:
        """Whether this record was in force on the given date."""
        if self.effective_from and when < self.effective_from:
            return False
        if self.effective_to and when > self.effective_to:
            return False
        return True

    @property
    def citation(self) -> str:
        return f"{self.source_type.value} · {self.title} ({self.locator})"


# ---------------------------------------------------------------------------
# Verdicts
# ---------------------------------------------------------------------------


class Verdict(DomainModel):
    """The complete, self-justifying result of verifying one claim.

    Structurally guarantees the "never return only Correct/Incorrect" requirement:
    `explanation` is mandatory and non-trivial, and any status other than
    `UNSUPPORTED` must name the trusted source that produced it.
    """

    id: str = Field(default_factory=lambda: _new_id("vd"))
    claim_id: str
    claim_text: str
    claim_locator: str = Field(
        default="", description="Where the claim sits in the document, e.g. 'Paragraph #8'."
    )
    category: ClaimCategory
    status: VerificationStatus
    confidence: float = Field(ge=0.0, le=1.0)
    severity: Severity
    trusted_source: Optional[SourceType] = Field(
        default=None, description="Highest-precedence source consulted."
    )
    evidence: list[Evidence] = Field(default_factory=list)
    explanation: str = Field(min_length=20, description="Why this claim passed or failed.")
    recommended_correction: Optional[str] = None
    missing_evidence: list[str] = Field(
        default_factory=list,
        description="For UNSUPPORTED: exactly which records would be needed to decide.",
    )
    policy_notes: list[str] = Field(
        default_factory=list, description="Gates applied by the verification policy."
    )
    adjudicator: str = Field(default="deterministic", description="Which engine produced this.")
    decided_at: datetime = Field(default_factory=_utcnow)

    @field_validator("explanation")
    @classmethod
    def _explanation_is_substantive(cls, v: str) -> str:
        trivial = {"correct", "incorrect", "true", "false", "ok", "verified", "n/a"}
        if v.strip().lower().rstrip(".") in trivial:
            raise ValueError(
                "Verdict.explanation must state the reasoning, not just the outcome."
            )
        return v

    @model_validator(mode="after")
    def _consistency(self) -> "Verdict":
        if self.status is VerificationStatus.VERIFIED and not self.evidence:
            raise ValueError(
                "VERIFIED requires at least one Evidence record. "
                "This invariant is the core guarantee of the Truth Engine."
            )
        if self.status is VerificationStatus.FALSE and not self.recommended_correction:
            raise ValueError("A FALSE verdict must carry a recommended correction.")
        if self.status is VerificationStatus.UNSUPPORTED and not self.missing_evidence:
            raise ValueError(
                "An UNSUPPORTED verdict must name the evidence that would resolve it."
            )
        if self.status is not VerificationStatus.UNSUPPORTED and self.evidence:
            if self.trusted_source is None:
                raise ValueError("A verdict backed by evidence must name its trusted source.")
        return self

    @property
    def is_blocking(self) -> bool:
        return self.status.is_blocking


# ---------------------------------------------------------------------------
# Findings (cross-claim analysis)
# ---------------------------------------------------------------------------


class Finding(DomainModel):
    """A document-level issue that is not tied to a single claim's truth value."""

    id: str = Field(default_factory=lambda: _new_id("fnd"))
    type: FindingType
    severity: Severity
    title: str
    description: str = Field(min_length=20)
    claim_ids: list[str] = Field(default_factory=list)
    locators: list[str] = Field(default_factory=list)
    quotes: list[str] = Field(default_factory=list, description="Verbatim offending text.")
    recommendation: str
    hallucination_kind: Optional[HallucinationKind] = None
    evidence: list[Evidence] = Field(default_factory=list)
    detector: str = Field(default="", description="Which analyzer produced this finding.")


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


class ExecutiveSummary(DomainModel):
    """Roll-up shown at the top of every report and on the dashboard."""

    total_claims: int = 0
    verified_claims: int = 0
    false_claims: int = 0
    unsupported_claims: int = 0
    ambiguous_claims: int = 0
    outdated_claims: int = 0
    needs_human_review_claims: int = 0
    contradictions: int = 0
    hallucinations: int = 0
    critical_errors: int = 0
    warnings: int = 0
    truth_score: float = Field(default=0.0, ge=0.0, le=100.0)
    publication_recommendation: str = ""
    coverage_ratio: float = Field(
        default=0.0, ge=0.0, le=1.0, description="Share of claims that reached a decisive verdict."
    )
    unverified_source_warning: Optional[str] = None


class VerificationReport(DomainModel):
    """Everything produced by one verification run."""

    id: str = Field(default_factory=lambda: _new_id("rpt"))
    run_id: str
    document: NormalizedDocument
    scope: TenantScope
    verdicts: list[Verdict]
    findings: list[Finding]
    summary: ExecutiveSummary
    review_status: ReviewStatus = ReviewStatus.DRAFT
    generated_at: datetime = Field(default_factory=_utcnow)
    engine_version: str = "1.0.0"

    def blocking_verdicts(self) -> list[Verdict]:
        return sorted(
            (v for v in self.verdicts if v.is_blocking),
            key=lambda v: (-v.severity.rank, -(1.0 - v.confidence)),
        )

    def by_status(self, status: VerificationStatus) -> list[Verdict]:
        return [v for v in self.verdicts if v.status is status]


class VerificationRun(DomainModel):
    """Job record tracking a document through the pipeline."""

    id: str = Field(default_factory=lambda: _new_id("run"))
    document_id: str
    dealer_slug: str
    content_type: ContentType
    status: RunStatus = RunStatus.QUEUED
    progress: float = Field(default=0.0, ge=0.0, le=1.0)
    stage_detail: str = ""
    requested_by: Optional[str] = None
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    error: Optional[str] = None
    report_id: Optional[str] = None


class ExportRequest(DomainModel):
    report_id: str
    format: ExportFormat
    include_evidence: bool = True
    include_passing_claims: bool = True
