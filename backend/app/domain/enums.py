"""Domain enumerations.

This module is intentionally free of any I/O, framework, or third-party dependency.
Everything downstream — API schemas, database models, prompts, exporters — imports its
vocabulary from here so there is exactly one definition of each concept.
"""

from __future__ import annotations

from enum import Enum


class StrEnum(str, Enum):
    """`str`-backed enum (stdlib `enum.StrEnum` is 3.11+; this keeps 3.9 support)."""

    def __str__(self) -> str:  # pragma: no cover - trivial
        return str(self.value)


# ---------------------------------------------------------------------------
# Verification outcomes
# ---------------------------------------------------------------------------


class VerificationStatus(StrEnum):
    """The outcome of verifying a single claim.

    The engine never returns a bare pass/fail — every status is accompanied by an
    explanation, the trusted source consulted, and supporting evidence.
    """

    VERIFIED = "VERIFIED"
    """Supported by at least one trusted-source record that directly entails the claim."""

    FALSE = "FALSE"
    """Contradicted by a trusted-source record. A correction is always supplied."""

    UNSUPPORTED = "UNSUPPORTED"
    """No trusted-source record addresses the claim. The missing evidence is named."""

    AMBIGUOUS = "AMBIGUOUS"
    """Evidence exists but is partial, conditional, or trim/configuration dependent."""

    OUTDATED = "OUTDATED"
    """Was true for a prior model year, offer window, or product generation."""

    NEEDS_HUMAN_REVIEW = "NEEDS_HUMAN_REVIEW"
    """Machine confidence or source trust is insufficient to publish without a specialist."""

    @property
    def is_blocking(self) -> bool:
        """Whether this status should block publication by default."""
        return self in {
            VerificationStatus.FALSE,
            VerificationStatus.UNSUPPORTED,
            VerificationStatus.OUTDATED,
            VerificationStatus.NEEDS_HUMAN_REVIEW,
        }


class Severity(StrEnum):
    """Business impact of an unresolved finding."""

    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"

    @property
    def weight(self) -> float:
        """Penalty weight used by the Truth Score. See `domain/scoring.py`."""
        return _SEVERITY_WEIGHTS[self]

    @property
    def rank(self) -> int:
        """Sort key; higher is more severe."""
        return _SEVERITY_RANK[self]


_SEVERITY_WEIGHTS = {
    Severity.CRITICAL: 1.00,
    Severity.HIGH: 0.60,
    Severity.MEDIUM: 0.30,
    Severity.LOW: 0.10,
}

_SEVERITY_RANK = {
    Severity.CRITICAL: 4,
    Severity.HIGH: 3,
    Severity.MEDIUM: 2,
    Severity.LOW: 1,
}


# ---------------------------------------------------------------------------
# Claim taxonomy
# ---------------------------------------------------------------------------


class ClaimCategory(StrEnum):
    """What kind of fact a claim asserts.

    The category selects which knowledge-base collections are searched, which
    validators run, and the baseline severity of a failure.
    """

    # Vehicle specification family
    VEHICLE_SPECIFICATION = "VEHICLE_SPECIFICATION"
    ENGINE = "ENGINE"
    HORSEPOWER = "HORSEPOWER"
    TORQUE = "TORQUE"
    TRANSMISSION = "TRANSMISSION"
    DRIVETRAIN = "DRIVETRAIN"
    FUEL_ECONOMY = "FUEL_ECONOMY"
    TOWING = "TOWING"
    DIMENSIONS = "DIMENSIONS"
    SAFETY = "SAFETY"
    TECHNOLOGY = "TECHNOLOGY"
    INTERIOR = "INTERIOR"
    EXTERIOR = "EXTERIOR"
    WARRANTY = "WARRANTY"

    # Commercial family
    PRICING = "PRICING"
    LEASE_OFFER = "LEASE_OFFER"
    FINANCE_OFFER = "FINANCE_OFFER"

    # Dealer family
    DEALER_INFORMATION = "DEALER_INFORMATION"
    BUSINESS_HOURS = "BUSINESS_HOURS"
    CONTACT_INFORMATION = "CONTACT_INFORMATION"
    AVAILABILITY = "AVAILABILITY"

    # Editorial family
    MARKETING_CLAIM = "MARKETING_CLAIM"
    COMPARISON = "COMPARISON"
    LEGAL_STATEMENT = "LEGAL_STATEMENT"

    @property
    def family(self) -> "ClaimFamily":
        return _CATEGORY_FAMILY[self]

    @property
    def baseline_severity(self) -> Severity:
        """Severity of an unresolved finding in this category, before modifiers."""
        return _CATEGORY_SEVERITY[self]


class ClaimFamily(StrEnum):
    """Coarse grouping used to route retrieval and pick validators."""

    VEHICLE = "VEHICLE"
    COMMERCIAL = "COMMERCIAL"
    DEALER = "DEALER"
    EDITORIAL = "EDITORIAL"


_CATEGORY_FAMILY = {
    ClaimCategory.VEHICLE_SPECIFICATION: ClaimFamily.VEHICLE,
    ClaimCategory.ENGINE: ClaimFamily.VEHICLE,
    ClaimCategory.HORSEPOWER: ClaimFamily.VEHICLE,
    ClaimCategory.TORQUE: ClaimFamily.VEHICLE,
    ClaimCategory.TRANSMISSION: ClaimFamily.VEHICLE,
    ClaimCategory.DRIVETRAIN: ClaimFamily.VEHICLE,
    ClaimCategory.FUEL_ECONOMY: ClaimFamily.VEHICLE,
    ClaimCategory.TOWING: ClaimFamily.VEHICLE,
    ClaimCategory.DIMENSIONS: ClaimFamily.VEHICLE,
    ClaimCategory.SAFETY: ClaimFamily.VEHICLE,
    ClaimCategory.TECHNOLOGY: ClaimFamily.VEHICLE,
    ClaimCategory.INTERIOR: ClaimFamily.VEHICLE,
    ClaimCategory.EXTERIOR: ClaimFamily.VEHICLE,
    ClaimCategory.WARRANTY: ClaimFamily.VEHICLE,
    ClaimCategory.PRICING: ClaimFamily.COMMERCIAL,
    ClaimCategory.LEASE_OFFER: ClaimFamily.COMMERCIAL,
    ClaimCategory.FINANCE_OFFER: ClaimFamily.COMMERCIAL,
    ClaimCategory.DEALER_INFORMATION: ClaimFamily.DEALER,
    ClaimCategory.BUSINESS_HOURS: ClaimFamily.DEALER,
    ClaimCategory.CONTACT_INFORMATION: ClaimFamily.DEALER,
    ClaimCategory.AVAILABILITY: ClaimFamily.DEALER,
    ClaimCategory.MARKETING_CLAIM: ClaimFamily.EDITORIAL,
    ClaimCategory.COMPARISON: ClaimFamily.EDITORIAL,
    ClaimCategory.LEGAL_STATEMENT: ClaimFamily.EDITORIAL,
}

# Baseline severity: how damaging is publishing this claim if it turns out wrong?
# Money, safety, and legal statements outrank descriptive copy.
_CATEGORY_SEVERITY = {
    ClaimCategory.VEHICLE_SPECIFICATION: Severity.HIGH,
    ClaimCategory.ENGINE: Severity.HIGH,
    ClaimCategory.HORSEPOWER: Severity.HIGH,
    ClaimCategory.TORQUE: Severity.HIGH,
    ClaimCategory.TRANSMISSION: Severity.MEDIUM,
    ClaimCategory.DRIVETRAIN: Severity.HIGH,
    ClaimCategory.FUEL_ECONOMY: Severity.CRITICAL,  # EPA figures are regulated
    ClaimCategory.TOWING: Severity.CRITICAL,  # capability claim with physical risk
    ClaimCategory.DIMENSIONS: Severity.MEDIUM,
    ClaimCategory.SAFETY: Severity.CRITICAL,
    ClaimCategory.TECHNOLOGY: Severity.MEDIUM,
    ClaimCategory.INTERIOR: Severity.LOW,
    ClaimCategory.EXTERIOR: Severity.LOW,
    ClaimCategory.WARRANTY: Severity.CRITICAL,  # contractual
    ClaimCategory.PRICING: Severity.CRITICAL,  # advertising law
    ClaimCategory.LEASE_OFFER: Severity.CRITICAL,
    ClaimCategory.FINANCE_OFFER: Severity.CRITICAL,
    ClaimCategory.DEALER_INFORMATION: Severity.HIGH,
    ClaimCategory.BUSINESS_HOURS: Severity.HIGH,
    ClaimCategory.CONTACT_INFORMATION: Severity.CRITICAL,  # a wrong number loses the lead
    ClaimCategory.AVAILABILITY: Severity.HIGH,
    ClaimCategory.MARKETING_CLAIM: Severity.HIGH,  # FTC substantiation
    ClaimCategory.COMPARISON: Severity.HIGH,
    ClaimCategory.LEGAL_STATEMENT: Severity.CRITICAL,
}


# ---------------------------------------------------------------------------
# Trusted sources
# ---------------------------------------------------------------------------


class SourceType(StrEnum):
    """Which trusted source a piece of evidence came from.

    Ordering matters: `priority` implements the mandated verification precedence.
    """

    CLIENT_KNOWLEDGE_BASE = "CLIENT_KNOWLEDGE_BASE"
    OEM_SPECIFICATION = "OEM_SPECIFICATION"
    OEM_PRESS_RELEASE = "OEM_PRESS_RELEASE"
    OEM_MEDIA_RESOURCE = "OEM_MEDIA_RESOURCE"
    INTERNAL_QA_RULE = "INTERNAL_QA_RULE"
    INTERNAL_STYLE_GUIDE = "INTERNAL_STYLE_GUIDE"

    @property
    def priority(self) -> int:
        """1 = highest precedence. Mirrors the documented source hierarchy."""
        return _SOURCE_PRIORITY[self]

    @property
    def tier_weight(self) -> float:
        """Multiplier applied to confidence for evidence from this source."""
        return _SOURCE_TIER_WEIGHT[self]


_SOURCE_PRIORITY = {
    SourceType.CLIENT_KNOWLEDGE_BASE: 1,
    SourceType.OEM_SPECIFICATION: 2,
    SourceType.OEM_PRESS_RELEASE: 3,
    SourceType.OEM_MEDIA_RESOURCE: 4,
    SourceType.INTERNAL_QA_RULE: 5,
    SourceType.INTERNAL_STYLE_GUIDE: 6,
}

_SOURCE_TIER_WEIGHT = {
    SourceType.CLIENT_KNOWLEDGE_BASE: 1.00,
    SourceType.OEM_SPECIFICATION: 1.00,
    SourceType.OEM_PRESS_RELEASE: 0.95,
    SourceType.OEM_MEDIA_RESOURCE: 0.90,
    SourceType.INTERNAL_QA_RULE: 0.85,
    SourceType.INTERNAL_STYLE_GUIDE: 0.80,
}


class TrustLevel(StrEnum):
    """How much a specific knowledge-base *record* has been vouched for.

    Distinct from `SourceType`: a record can live in the OEM specification collection
    while still being unverified sample data. Trust level caps both the verdict the
    engine may reach and the confidence it may report.
    """

    OEM_OFFICIAL = "oem_official"
    OEM_PRESS = "oem_press"
    CLIENT_VERIFIED = "client_verified"
    CLIENT_SUPPLIED = "client_supplied"
    SAMPLE_UNVERIFIED = "sample_unverified"

    @property
    def confidence_ceiling(self) -> float:
        return _TRUST_CEILING[self]

    @property
    def permits_verified_status(self) -> bool:
        """Whether evidence at this trust level may produce a `VERIFIED` verdict."""
        return self in {
            TrustLevel.OEM_OFFICIAL,
            TrustLevel.OEM_PRESS,
            TrustLevel.CLIENT_VERIFIED,
        }


_TRUST_CEILING = {
    TrustLevel.OEM_OFFICIAL: 1.00,
    TrustLevel.OEM_PRESS: 0.95,
    TrustLevel.CLIENT_VERIFIED: 0.95,
    TrustLevel.CLIENT_SUPPLIED: 0.70,
    TrustLevel.SAMPLE_UNVERIFIED: 0.50,
}


# ---------------------------------------------------------------------------
# Findings, documents, workflow
# ---------------------------------------------------------------------------


class FindingType(StrEnum):
    """Cross-claim issues surfaced by the analysis modules."""

    CONTRADICTION = "CONTRADICTION"
    HALLUCINATION = "HALLUCINATION"
    OUTDATED_CONTENT = "OUTDATED_CONTENT"
    UNSUPPORTED_MARKETING = "UNSUPPORTED_MARKETING"
    OEM_COMPLIANCE = "OEM_COMPLIANCE"
    MISSING_DISCLAIMER = "MISSING_DISCLAIMER"
    STYLE_VIOLATION = "STYLE_VIOLATION"
    CROSS_DEALER_REFERENCE = "CROSS_DEALER_REFERENCE"


class HallucinationKind(StrEnum):
    """Specific fabrication patterns the hallucination detector looks for."""

    NONEXISTENT_FEATURE = "NONEXISTENT_FEATURE"
    INVALID_COLOR = "INVALID_COLOR"
    WRONG_TRIM_NAME = "WRONG_TRIM_NAME"
    INCORRECT_SPECIFICATION = "INCORRECT_SPECIFICATION"
    FABRICATED_PACKAGE = "FABRICATED_PACKAGE"
    INVENTED_AWARD = "INVENTED_AWARD"
    FALSE_PRICING = "FALSE_PRICING"
    FAKE_CAPABILITY = "FAKE_CAPABILITY"


class ContentType(StrEnum):
    """The kind of deliverable under review. Drives which QA rule packs apply."""

    BLOG_ARTICLE = "BLOG_ARTICLE"
    VEHICLE_RESEARCH_PAGE = "VEHICLE_RESEARCH_PAGE"
    LANDING_PAGE = "LANDING_PAGE"
    MODEL_COMPARISON_PAGE = "MODEL_COMPARISON_PAGE"
    FINANCE_PAGE = "FINANCE_PAGE"
    LEASE_PAGE = "LEASE_PAGE"
    VEHICLE_DESCRIPTION_PAGE = "VEHICLE_DESCRIPTION_PAGE"
    DEALER_SERVICE_PAGE = "DEALER_SERVICE_PAGE"
    SEO_CONTENT = "SEO_CONTENT"
    MARKETING_CONTENT = "MARKETING_CONTENT"
    OTHER = "OTHER"


class SourceFormat(StrEnum):
    """Accepted ingestion formats."""

    TEXT = "TEXT"
    MARKDOWN = "MARKDOWN"
    HTML = "HTML"
    PDF = "PDF"
    DOCX = "DOCX"
    URL = "URL"


class BlockType(StrEnum):
    """Structural elements preserved through normalization."""

    HEADING = "HEADING"
    PARAGRAPH = "PARAGRAPH"
    LIST_ITEM = "LIST_ITEM"
    TABLE_ROW = "TABLE_ROW"
    QUOTE = "QUOTE"
    CODE = "CODE"


class ReviewStatus(StrEnum):
    """Approval workflow state for a verification run."""

    DRAFT = "DRAFT"
    IN_REVIEW = "IN_REVIEW"
    CHANGES_REQUESTED = "CHANGES_REQUESTED"
    APPROVED = "APPROVED"
    PUBLISHED = "PUBLISHED"
    REJECTED = "REJECTED"


class RunStatus(StrEnum):
    """Lifecycle of a verification job."""

    QUEUED = "QUEUED"
    INGESTING = "INGESTING"
    EXTRACTING = "EXTRACTING"
    VERIFYING = "VERIFYING"
    ANALYZING = "ANALYZING"
    REPORTING = "REPORTING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"

    @property
    def is_terminal(self) -> bool:
        return self in {RunStatus.COMPLETED, RunStatus.FAILED}


class UserRole(StrEnum):
    """RBAC roles. See `core/security.py` for the permission matrix."""

    ADMIN = "ADMIN"
    QA_SPECIALIST = "QA_SPECIALIST"
    EDITOR = "EDITOR"
    VIEWER = "VIEWER"


class ExportFormat(StrEnum):
    PDF = "PDF"
    XLSX = "XLSX"
    CSV = "CSV"
    JSON = "JSON"
