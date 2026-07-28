"""OEM compliance and QA-rule enforcement.

Two responsibilities:

* **OEM compliance** — official naming, trademark usage, and approved product
  terminology, checked against the brand's terminology pack. Manufacturers audit
  dealer content for exactly this, and a franchise breach is a business problem long
  before it is an editorial one.
* **QA rules** — the agency's declarative house rules plus the client's own, evaluated
  against the whole document. This is how "every advertised payment needs its
  disclaimer" becomes an executable check instead of a line in a handbook.

QA rules are data, not code: `trigger` arms the rule, then `requires` must be present
or `forbids` must be absent. Adding a rule is a YAML edit.
"""

from __future__ import annotations

import re
from typing import Optional, Sequence

from app.domain.enums import ContentType, FindingType, Severity
from app.domain.models import Claim, Finding, NormalizedDocument, TenantScope
from app.modules.knowledge.repository import KnowledgeRepository
from app.modules.knowledge.schema import QARule


class ComplianceAnalyzer:
    """Checks OEM terminology and evaluates declarative QA rules."""

    name = "compliance"

    def __init__(self, repository: KnowledgeRepository) -> None:
        self._repository = repository

    def detect(
        self,
        *,
        document: NormalizedDocument,
        claims: Sequence[Claim],
        scope: TenantScope,
    ) -> list[Finding]:
        findings: list[Finding] = []
        findings.extend(self._terminology(claims, scope))
        findings.extend(self._preferred_terms(claims, scope))
        findings.extend(self._qa_rules(document, claims, scope))
        return findings

    # -- OEM terminology ---------------------------------------------------

    def _terminology(self, claims: Sequence[Claim], scope: TenantScope) -> list[Finding]:
        pack = self._repository.brand_pack(scope)
        if pack is None:
            return []

        findings: list[Finding] = []
        for entry in pack.terminology:
            # Match the official name with trademark symbols stripped: copy that writes
            # "Aurora SafeGuard 360" without the ® is using the correct product name,
            # and reporting it as the wrong name would bury the genuine violations.
            official_pattern = re.compile(
                rf"\b{re.escape(_strip_marks(entry.official))}", re.I
            )

            for variant in entry.incorrect_variants:
                # A variant that is a substring of the official name (e.g. "EyeSight"
                # inside "EyeSight® Driver Assist Technology") only counts as a
                # violation where the official form is not also present.
                pattern = re.compile(rf"\b{re.escape(variant)}\b", re.I)
                hits = [
                    c
                    for c in claims
                    if pattern.search(c.verbatim) and not official_pattern.search(c.verbatim)
                ]
                if not hits:
                    continue

                findings.append(
                    Finding(
                        type=FindingType.OEM_COMPLIANCE,
                        severity=Severity.MEDIUM,
                        title=f'Incorrect {pack.brand} terminology: "{variant}"',
                        description=(
                            f'The content writes "{variant}". The official {pack.brand} '
                            f'{entry.category} name is "{entry.official}'
                            f'{entry.trademark or ""}". '
                            + (entry.usage_note or "")
                            + " Manufacturers audit dealer content for naming and trademark "
                            "compliance, and incorrect product names are the most frequently "
                            "cited violation."
                        ).strip(),
                        claim_ids=[c.id for c in hits],
                        locators=[c.locator for c in hits],
                        quotes=[c.verbatim for c in hits[:3]],
                        recommendation=(
                            f'Replace "{variant}" with "{entry.official}'
                            f'{entry.trademark or ""}" on first mention'
                            + (
                                f", then \"{entry.official}\" thereafter."
                                if entry.trademark
                                else "."
                            )
                        ),
                        detector=self.name,
                    )
                )
        return findings

    # -- style guide preferred terms ---------------------------------------

    def _preferred_terms(self, claims: Sequence[Claim], scope: TenantScope) -> list[Finding]:
        preferences: dict[str, str] = {}
        for guide in self._repository.style_guides(scope):
            preferences.update(guide.preferred_terms)

        findings: list[Finding] = []
        for discouraged, preferred in preferences.items():
            pattern = re.compile(rf"\b{re.escape(discouraged)}\b", re.I)
            hits = [c for c in claims if pattern.search(c.verbatim)]
            if not hits:
                continue
            findings.append(
                Finding(
                    type=FindingType.STYLE_VIOLATION,
                    severity=Severity.LOW,
                    title=f'Style: use "{preferred}" rather than "{discouraged}"',
                    description=(
                        f'The style guide prefers "{preferred}" over "{discouraged}". This '
                        f"appears in {len(hits)} statement(s). Consistent terminology across a "
                        "client's content is what makes the whole site read as one voice."
                    ),
                    claim_ids=[c.id for c in hits],
                    locators=[c.locator for c in hits],
                    quotes=[c.verbatim for c in hits[:3]],
                    recommendation=f'Replace "{discouraged}" with "{preferred}".',
                    detector=self.name,
                )
            )
        return findings

    # -- declarative QA rules ----------------------------------------------

    def _qa_rules(
        self,
        document: NormalizedDocument,
        claims: Sequence[Claim],
        scope: TenantScope,
    ) -> list[Finding]:
        text = document.raw_text
        findings: list[Finding] = []

        for rule in self._repository.qa_rules(scope):
            if not self._applies(rule, document.content_type):
                continue

            trigger_match = self._search(rule.trigger, text)
            if rule.trigger and not trigger_match:
                continue

            violated, detail = self._evaluate(rule, text)
            if not violated:
                continue

            offending = self._offending_claims(rule, claims, trigger_match)
            findings.append(
                Finding(
                    type=(
                        FindingType.MISSING_DISCLAIMER
                        if rule.requires and "disclaimer" in rule.id.lower()
                        else FindingType.OEM_COMPLIANCE
                    ),
                    severity=_severity(rule.severity),
                    title=f"QA rule {rule.id}: {rule.description.strip().rstrip('.')}",
                    description=(
                        f"{rule.description.strip()} {detail} This rule is defined in the "
                        "knowledge base and applies to every piece of content this client "
                        "publishes."
                    ),
                    claim_ids=[c.id for c in offending],
                    locators=[c.locator for c in offending] or ["Whole document"],
                    quotes=[c.verbatim for c in offending[:3]]
                    or ([trigger_match] if trigger_match else []),
                    recommendation=rule.recommendation.strip(),
                    detector=f"{self.name}:{rule.id}",
                )
            )
        return findings

    @staticmethod
    def _applies(rule: QARule, content_type: ContentType) -> bool:
        if not rule.applies_to_content_types:
            return True
        return content_type.value in rule.applies_to_content_types

    @staticmethod
    def _evaluate(rule: QARule, text: str) -> tuple[bool, str]:
        """Whether the rule is violated, plus a sentence explaining how."""
        if rule.requires:
            if not re.search(rule.requires, text):
                return True, (
                    "The condition that arms this rule is present in the content, but the "
                    "required accompanying language is missing."
                )
        if rule.forbids:
            match = re.search(rule.forbids, text)
            if match:
                return True, f'The content contains prohibited language: "{match.group(0)}".'
        return False, ""

    @staticmethod
    def _offending_claims(
        rule: QARule, claims: Sequence[Claim], trigger_match: Optional[str]
    ) -> list[Claim]:
        """Claims that armed the rule, so the finding points somewhere specific."""
        if not rule.trigger:
            return []
        try:
            pattern = re.compile(rule.trigger)
        except re.error:
            return []
        return [c for c in claims if pattern.search(c.verbatim)][:6]

    @staticmethod
    def _search(pattern: Optional[str], text: str) -> Optional[str]:
        if not pattern:
            return None
        try:
            match = re.search(pattern, text)
        except re.error:
            return None
        return match.group(0) if match else None


def _strip_marks(value: str) -> str:
    """Remove trademark symbols so name matching compares the words, not the glyphs."""
    return re.sub(r"[®™©]", "", value).strip()


def _severity(value: str) -> Severity:
    try:
        return Severity(value.upper())
    except ValueError:  # pragma: no cover - schema already validates this
        return Severity.MEDIUM
