"""Evidence Engine.

Assembles the evidence panel the dashboard and the exported report render: for a
given verdict, which records were consulted, what each one says verbatim, how
authoritative it is, and whether it was in force on the review date.

Kept as its own module because evidence presentation is a first-class product
surface, not a formatting detail of the report. A reviewer's whole job is deciding
whether the cited record actually settles the claim, and they can only do that if the
evidence is shown to them intact — never summarized, never re-worded by a model.
"""

from __future__ import annotations

from datetime import date
from typing import Optional, Sequence

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import SourceType, TrustLevel
from app.domain.models import Evidence, TenantScope, Verdict
from app.modules.knowledge.repository import KnowledgeRepository


class EvidenceView(BaseModel):
    """One evidence record, prepared for display."""

    model_config = ConfigDict(extra="forbid")

    record_id: str
    title: str
    excerpt: str
    source_type: SourceType
    source_label: str
    source_priority: int
    trust_level: TrustLevel
    trust_label: str
    can_substantiate: bool
    locator: str
    collection: str
    retrieval_score: float
    validity: str
    in_force: bool
    attributes: dict = Field(default_factory=dict)


class EvidencePanel(BaseModel):
    """Everything the evidence panel needs for one verdict."""

    model_config = ConfigDict(extra="forbid")

    verdict_id: str
    claim_text: str
    status: str
    confidence: float
    primary_source: Optional[SourceType] = None
    items: list[EvidenceView] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    policy_notes: list[str] = Field(default_factory=list)
    caveat: Optional[str] = None


_SOURCE_LABELS = {
    SourceType.CLIENT_KNOWLEDGE_BASE: "Client knowledge base",
    SourceType.OEM_SPECIFICATION: "Official OEM specification",
    SourceType.OEM_PRESS_RELEASE: "Official OEM press release",
    SourceType.OEM_MEDIA_RESOURCE: "Official OEM media resource",
    SourceType.INTERNAL_QA_RULE: "Internal QA rule",
    SourceType.INTERNAL_STYLE_GUIDE: "Internal style guide",
}

_TRUST_LABELS = {
    TrustLevel.OEM_OFFICIAL: "Official OEM data",
    TrustLevel.OEM_PRESS: "OEM press material",
    TrustLevel.CLIENT_VERIFIED: "Client-verified",
    TrustLevel.CLIENT_SUPPLIED: "Client-supplied, not yet signed off",
    TrustLevel.SAMPLE_UNVERIFIED: "Unverified seed data — not substantiation",
}


class EvidenceService:
    """Prepares evidence for human consumption."""

    def __init__(self, repository: KnowledgeRepository) -> None:
        self._repository = repository

    def panel(self, verdict: Verdict, *, as_of: date) -> EvidencePanel:
        items = [self._view(e, as_of=as_of) for e in verdict.evidence]
        items.sort(key=lambda v: (v.source_priority, -v.retrieval_score))

        return EvidencePanel(
            verdict_id=verdict.id,
            claim_text=verdict.claim_text,
            status=verdict.status.value,
            confidence=verdict.confidence,
            primary_source=verdict.trusted_source,
            items=items,
            missing_evidence=list(verdict.missing_evidence),
            policy_notes=list(verdict.policy_notes),
            caveat=self._caveat(items),
        )

    def panels(self, verdicts: Sequence[Verdict], *, as_of: date) -> list[EvidencePanel]:
        return [self.panel(v, as_of=as_of) for v in verdicts]

    def resolve_record(self, scope: TenantScope, record_id: str) -> Optional[dict]:
        """Full knowledge-base record behind a citation, for the source viewer.

        Scoped: a record id from another dealership resolves to `None` rather than
        leaking, even if a caller somehow obtains the id.
        """
        record = self._repository.record(scope, record_id)
        return record.model_dump(mode="json") if record else None

    # -- internals ---------------------------------------------------------

    def _view(self, evidence: Evidence, *, as_of: date) -> EvidenceView:
        return EvidenceView(
            record_id=evidence.record_id,
            title=evidence.title,
            excerpt=evidence.excerpt,
            source_type=evidence.source_type,
            source_label=_SOURCE_LABELS.get(evidence.source_type, evidence.source_type.value),
            source_priority=evidence.source_type.priority,
            trust_level=evidence.trust_level,
            trust_label=_TRUST_LABELS.get(evidence.trust_level, evidence.trust_level.value),
            can_substantiate=evidence.trust_level.permits_verified_status,
            locator=evidence.locator,
            collection=evidence.collection,
            retrieval_score=evidence.retrieval_score,
            validity=self._validity(evidence),
            in_force=evidence.is_effective_on(as_of),
            attributes=dict(evidence.attributes),
        )

    @staticmethod
    def _validity(evidence: Evidence) -> str:
        if evidence.effective_from or evidence.effective_to:
            start = evidence.effective_from.isoformat() if evidence.effective_from else "unstated"
            end = evidence.effective_to.isoformat() if evidence.effective_to else "unstated"
            return f"In force {start} → {end}"
        if evidence.published_at:
            return f"Published {evidence.published_at.isoformat()}"
        return "No stated validity window"

    @staticmethod
    def _caveat(items: Sequence[EvidenceView]) -> Optional[str]:
        """A plain warning when the evidence shown cannot actually substantiate."""
        if not items:
            return None
        if not any(i.can_substantiate for i in items):
            return (
                "None of the records shown carry sufficient trust to substantiate a claim. "
                "They are displayed so a reviewer can see what was consulted, not as proof."
            )
        if any(not i.in_force for i in items):
            return (
                "At least one record shown was outside its validity window on the review "
                "date. Check the validity line before relying on it."
            )
        return None
