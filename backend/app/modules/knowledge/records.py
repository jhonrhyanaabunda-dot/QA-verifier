"""The flattened knowledge record.

Retrieval does not search YAML trees; it searches a flat list of `KnowledgeRecord`s.
Every record is one self-contained, quotable fact with its own provenance, tenancy,
validity window, and the set of claim categories it is competent to adjudicate.

This flattening is where tenancy is stamped in. A record built from a client profile
carries `tenant = <dealer slug>`; a record built from an OEM pack carries `tenant =
None` and a `brand`. The repository refuses to hand back any record whose tenancy does
not match the active `TenantScope`, which is what makes cross-dealer contamination
impossible rather than merely discouraged.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import ClaimCategory, SourceType, TrustLevel
from app.domain.models import Evidence


class KnowledgeRecord(BaseModel):
    """One atomic, quotable fact in the knowledge base."""

    model_config = ConfigDict(extra="forbid")

    id: str
    collection: str = Field(description="Dotted collection key, e.g. 'oem.spec.horsepower'.")
    source_type: SourceType
    trust_level: TrustLevel
    title: str
    text: str = Field(description="Verbatim, human-readable statement of the fact.")
    locator: str = Field(description="`<file path>#<record path>` for audit trails.")

    tenant: Optional[str] = Field(
        default=None, description="Dealer slug. None means brand-level or global."
    )
    brand: Optional[str] = Field(default=None, description="Manufacturer, if brand-scoped.")

    categories: list[ClaimCategory] = Field(
        default_factory=list,
        description="Claim categories this record can decide. Empty = any category.",
    )
    vehicle_key: Optional[str] = Field(
        default=None, description="'<year> <make> <model>' when the record is vehicle-specific."
    )
    attributes: dict[str, Any] = Field(default_factory=dict)

    effective_from: Optional[date] = None
    effective_to: Optional[date] = None
    published_at: Optional[date] = None

    def is_effective_on(self, when: date) -> bool:
        if self.effective_from and when < self.effective_from:
            return False
        if self.effective_to and when > self.effective_to:
            return False
        return True

    def serves_category(self, category: ClaimCategory) -> bool:
        return not self.categories or category in self.categories

    def to_evidence(self, retrieval_score: float = 0.0) -> Evidence:
        """Project this record into the evidence shape used by verdicts and reports."""
        return Evidence(
            source_type=self.source_type,
            trust_level=self.trust_level,
            record_id=self.id,
            collection=self.collection,
            title=self.title,
            excerpt=self.text,
            locator=self.locator,
            retrieval_score=max(0.0, min(1.0, retrieval_score)),
            vehicle_key=self.vehicle_key,
            effective_from=self.effective_from,
            effective_to=self.effective_to,
            published_at=self.published_at,
            attributes=dict(self.attributes),
        )
