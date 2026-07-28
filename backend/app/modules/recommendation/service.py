"""Recommendation Engine.

Verdicts and findings each carry their own remedy. This module turns that scattered
advice into one ordered remediation plan a writer can work top to bottom.

Three things make the plan usable rather than merely complete:

* **Ordering by cost of being wrong**, not by document order. A false lease payment in
  the footer outranks an ambiguous cargo figure in the opening paragraph.
* **Consolidation.** Six statements repeating the same wrong horsepower figure are one
  fix, described once, with all six locations listed.
* **Explicit blockers.** The plan states plainly which items must be resolved before
  publication and which are advisory, so nobody has to infer the gate from a score.
"""

from __future__ import annotations

import re
from typing import Optional, Sequence

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import FindingType, Severity, VerificationStatus
from app.domain.models import Finding, Verdict


class RemediationItem(BaseModel):
    """One actionable fix."""

    model_config = ConfigDict(extra="forbid")

    order: int
    severity: Severity
    blocking: bool = Field(description="Whether publication is gated on this item.")
    title: str
    reason: str = Field(description="Why this must change, in the reviewer's language.")
    action: str = Field(description="What to do, concretely.")
    locators: list[str] = Field(default_factory=list)
    quotes: list[str] = Field(default_factory=list)
    source_ids: list[str] = Field(
        default_factory=list, description="Verdict or finding ids this consolidates."
    )
    category: str = ""


class RemediationPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[RemediationItem] = Field(default_factory=list)
    blocking_count: int = 0
    advisory_count: int = 0
    summary: str = ""

    @property
    def blocking_items(self) -> list[RemediationItem]:
        return [i for i in self.items if i.blocking]


class RecommendationService:
    """Builds the ordered remediation plan for a verification run."""

    #: Statuses that gate publication.
    _BLOCKING_STATUSES = {
        VerificationStatus.FALSE,
        VerificationStatus.OUTDATED,
        VerificationStatus.UNSUPPORTED,
    }

    #: Finding types that gate publication regardless of severity.
    _BLOCKING_FINDINGS = {
        FindingType.CONTRADICTION,
        FindingType.HALLUCINATION,
        FindingType.MISSING_DISCLAIMER,
        FindingType.CROSS_DEALER_REFERENCE,
    }

    def build(
        self, *, verdicts: Sequence[Verdict], findings: Sequence[Finding]
    ) -> RemediationPlan:
        raw = self._from_verdicts(verdicts) + self._from_findings(findings)
        consolidated = self._consolidate(raw)

        ordered = sorted(
            consolidated,
            key=lambda item: (
                not item["blocking"],
                -item["severity"].rank,
                item["title"],
            ),
        )

        items = [
            RemediationItem(order=index, **payload)
            for index, payload in enumerate(ordered, start=1)
        ]
        blocking = sum(1 for i in items if i.blocking)

        return RemediationPlan(
            items=items,
            blocking_count=blocking,
            advisory_count=len(items) - blocking,
            summary=self._summarize(blocking, len(items) - blocking),
        )

    # -- sources -----------------------------------------------------------

    def _from_verdicts(self, verdicts: Sequence[Verdict]) -> list[dict]:
        payloads: list[dict] = []
        for verdict in verdicts:
            if verdict.status is VerificationStatus.VERIFIED:
                continue

            action = verdict.recommended_correction or self._default_action(verdict)
            payloads.append(
                {
                    "severity": verdict.severity,
                    "blocking": verdict.status in self._BLOCKING_STATUSES,
                    "title": self._verdict_title(verdict),
                    "reason": verdict.explanation,
                    "action": action,
                    "locators": [],
                    "quotes": [verdict.claim_text],
                    "source_ids": [verdict.id],
                    "category": verdict.category.value,
                }
            )
        return payloads

    def _from_findings(self, findings: Sequence[Finding]) -> list[dict]:
        return [
            {
                "severity": finding.severity,
                "blocking": (
                    finding.type in self._BLOCKING_FINDINGS
                    or finding.severity is Severity.CRITICAL
                ),
                "title": finding.title,
                "reason": finding.description,
                "action": finding.recommendation,
                "locators": list(finding.locators),
                "quotes": list(finding.quotes),
                "source_ids": [finding.id],
                "category": finding.type.value,
            }
            for finding in findings
        ]

    # -- consolidation -----------------------------------------------------

    @staticmethod
    def _consolidate(payloads: Sequence[dict]) -> list[dict]:
        """Merge items whose action is the same fix in the same place."""
        merged: dict[str, dict] = {}

        for payload in payloads:
            key = _normalize(payload["action"]) or _normalize(payload["title"])
            existing = merged.get(key)
            if existing is None:
                merged[key] = dict(payload)
                continue

            existing["locators"] = _unique(existing["locators"] + payload["locators"])
            existing["quotes"] = _unique(existing["quotes"] + payload["quotes"])
            existing["source_ids"] = _unique(existing["source_ids"] + payload["source_ids"])
            existing["blocking"] = existing["blocking"] or payload["blocking"]
            if payload["severity"].rank > existing["severity"].rank:
                existing["severity"] = payload["severity"]
                existing["title"] = payload["title"]

        # Reflect the consolidation in the text so a merged item reads correctly.
        for item in merged.values():
            occurrences = len(item["quotes"])
            if occurrences > 1:
                item["title"] = f"{item['title']} ({occurrences} occurrences)"
                item["reason"] = (
                    f"{item['reason']} This same correction applies in {occurrences} places; "
                    "fix them together so the document stays internally consistent."
                )
        return list(merged.values())

    # -- text --------------------------------------------------------------

    @staticmethod
    def _verdict_title(verdict: Verdict) -> str:
        label = verdict.category.value.replace("_", " ").title()
        prefix = {
            VerificationStatus.FALSE: "Incorrect",
            VerificationStatus.UNSUPPORTED: "Unsubstantiated",
            VerificationStatus.OUTDATED: "Expired or superseded",
            VerificationStatus.AMBIGUOUS: "Ambiguous",
            VerificationStatus.NEEDS_HUMAN_REVIEW: "Needs specialist review:",
        }.get(verdict.status, "Review")
        return f"{prefix} {label.lower()} claim".replace("review: ", "review — ")

    @staticmethod
    def _default_action(verdict: Verdict) -> str:
        if verdict.status is VerificationStatus.UNSUPPORTED:
            gaps = "; ".join(verdict.missing_evidence) or "the supporting record"
            return (
                f"Obtain and load the missing evidence, then re-run verification. Required: "
                f"{gaps}. If the evidence cannot be obtained, remove the statement — an "
                "unverifiable claim must not be published."
            )
        if verdict.status is VerificationStatus.AMBIGUOUS:
            return (
                "Narrow the statement so it is unambiguous — name the trim, drivetrain, or "
                "configuration the figure applies to."
            )
        if verdict.status is VerificationStatus.NEEDS_HUMAN_REVIEW:
            return (
                "Route to a Senior Automotive QA Specialist. The engine reached this point "
                "without sufficient confidence or source authority to decide automatically."
            )
        return "Review this statement against the trusted source and correct it."

    @staticmethod
    def _summarize(blocking: int, advisory: int) -> str:
        if blocking == 0 and advisory == 0:
            return "No remediation required. Every claim resolved against a trusted source."
        if blocking == 0:
            return (
                f"No publication blockers. {advisory} advisory improvement(s) are recommended "
                "before this content goes live."
            )
        return (
            f"{blocking} item(s) block publication and must be resolved first"
            + (f", plus {advisory} advisory improvement(s)." if advisory else ".")
        )


def _normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()[:180]


def _unique(values: Sequence[str]) -> list[str]:
    seen: dict[str, None] = {}
    for value in values:
        seen.setdefault(value, None)
    return list(seen)
