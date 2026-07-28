"""Marketing-claim validation.

Unsupported superlatives are the single most common compliance failure in dealership
content, and the most reliably expensive one: "best-in-class", "safest", "most
reliable", "#1 dealer" are advertising claims that require substantiation at the time
of publication under FTC guidance.

This detector explains *why* each phrase is unsupported rather than just flagging it —
what specific substantiation would be needed, and what to write instead. A flag with no
remedy trains writers to work around the checker; a flag with a rewrite gets fixed.

It also enforces client-specific prohibited language and the agency style guide's
banned terms, since those are contractual commitments the agency has already made.
"""

from __future__ import annotations

import re
from typing import Sequence

from app.domain.enums import (
    ClaimCategory,
    FindingType,
    Severity,
    VerificationStatus,
)
from app.domain.models import Claim, Finding, TenantScope, Verdict
from app.domain.text import COMPARISON_PATTERNS, find_superlatives
from app.modules.knowledge.repository import KnowledgeRepository

#: Substantiation a specific superlative needs, keyed by its label.
_SUBSTANTIATION_GUIDE: dict[str, str] = {
    "best-in-class": (
        "the class definition (which vehicles are in the comparison set), the attribute "
        "being compared, the data source, and the date the comparison was true"
    ),
    "best": "a defined comparison set, a measurable attribute, and a cited source",
    "most reliable": (
        "a named reliability study (for example J.D. Power or Consumer Reports), its "
        "publication year, and the segment it covers"
    ),
    "safest": (
        "a named safety rating body (IIHS or NHTSA), the exact rating, the model year "
        "it applies to, and the comparison set"
    ),
    "industry leading": "the industry metric, the ranking source, and the measurement date",
    "number one": "the ranking body, the ranking basis, the geography, and the period",
    "unbeatable": "a price-comparison methodology and its date, or removal of the claim",
    "lowest price": (
        "a documented price comparison across named competitors, dated, with the "
        "geography it covers"
    ),
    "guaranteed": "the exact written terms of the guarantee and its qualifying conditions",
    "first ever": "a manufacturer press release establishing the first-in-market claim",
    "most awarded": "an enumerated award list with awarding bodies and dates",
    "longest lasting": "a longevity study with its methodology, source and date",
    "fastest": "the measured figure, the test conditions, and the comparison set",
    "largest": "the counted quantity, the geography, and the date it was counted",
    "only": "the comparison set and a source showing no competitor offers the same",
}

_REWRITE_TEMPLATE = (
    "Replace the superlative with the specific, verifiable fact underneath it. Instead "
    'of "{phrase}", state the measurement from the specification — a number a reader '
    "can check is more persuasive than a claim they cannot."
)


class MarketingClaimValidator:
    """Flags unsupported superlatives, comparisons, and prohibited language."""

    name = "marketing"

    def __init__(self, repository: KnowledgeRepository) -> None:
        self._repository = repository

    def detect(
        self,
        *,
        claims: Sequence[Claim],
        verdicts: Sequence[Verdict],
        scope: TenantScope,
    ) -> list[Finding]:
        by_claim = {v.claim_id: v for v in verdicts}
        findings: list[Finding] = []

        findings.extend(self._unsupported_superlatives(claims, by_claim))
        findings.extend(self._unsubstantiated_comparisons(claims, by_claim))
        findings.extend(self._prohibited_language(claims, scope))
        return findings

    # -- superlatives ------------------------------------------------------

    def _unsupported_superlatives(
        self, claims: Sequence[Claim], by_claim: dict[str, Verdict]
    ) -> list[Finding]:
        findings: list[Finding] = []

        for claim in claims:
            superlatives = find_superlatives(claim.verbatim)
            if not superlatives:
                continue

            verdict = by_claim.get(claim.id)
            if verdict and verdict.status is VerificationStatus.VERIFIED:
                continue  # an approved, substantiated phrase

            label, phrase = superlatives[0]
            needed = _SUBSTANTIATION_GUIDE.get(
                label, "a citable, dated source naming the comparison set"
            )

            findings.append(
                Finding(
                    type=FindingType.UNSUPPORTED_MARKETING,
                    severity=Severity.HIGH,
                    title=f'Unsupported superlative: "{phrase}"',
                    description=(
                        f'The content asserts "{phrase}" as a statement of fact. No trusted '
                        "source in scope substantiates it. To publish this claim the copy "
                        f"needs {needed}. Absolute superlatives without substantiation are "
                        "unsubstantiated advertising claims, and the agency — not the model "
                        "that drafted the copy — carries the exposure."
                    ),
                    claim_ids=[claim.id],
                    locators=[claim.locator],
                    quotes=[claim.verbatim],
                    recommendation=(
                        _REWRITE_TEMPLATE.format(phrase=phrase)
                        + f" If the claim is genuinely supportable, add {needed} in the same "
                        "sentence and load the source into the knowledge base."
                    ),
                    evidence=list(verdict.evidence) if verdict else [],
                    detector=self.name,
                )
            )
        return findings

    # -- comparisons -------------------------------------------------------

    def _unsubstantiated_comparisons(
        self, claims: Sequence[Claim], by_claim: dict[str, Verdict]
    ) -> list[Finding]:
        findings: list[Finding] = []

        for claim in claims:
            if not any(p.search(claim.verbatim) for p in COMPARISON_PATTERNS):
                continue
            if claim.category not in (
                ClaimCategory.COMPARISON,
                ClaimCategory.MARKETING_CLAIM,
            ):
                continue

            verdict = by_claim.get(claim.id)
            if verdict and verdict.status is VerificationStatus.VERIFIED:
                continue

            findings.append(
                Finding(
                    type=FindingType.UNSUPPORTED_MARKETING,
                    severity=Severity.HIGH,
                    title="Comparative claim without a substantiated basis",
                    description=(
                        "The content compares this vehicle or dealership against something "
                        "else without a verifiable basis in scope. A comparative claim needs "
                        "the competing product identified, the attribute compared, both "
                        "figures, and the date the comparison held. Comparative advertising "
                        "is also the category most likely to draw a competitor complaint."
                    ),
                    claim_ids=[claim.id],
                    locators=[claim.locator],
                    quotes=[claim.verbatim],
                    recommendation=(
                        "Rewrite the comparison around two verifiable specification figures "
                        "with both sources cited, or remove the comparison and state this "
                        "vehicle's figure on its own."
                    ),
                    evidence=list(verdict.evidence) if verdict else [],
                    detector=self.name,
                )
            )
        return findings

    # -- prohibited language ------------------------------------------------

    def _prohibited_language(
        self, claims: Sequence[Claim], scope: TenantScope
    ) -> list[Finding]:
        profile = self._repository.profile(scope)
        banned: dict[str, str] = {
            phrase.lower(): "client's prohibited-language list"
            for phrase in profile.prohibited_language
        }
        for guide in self._repository.style_guides(scope):
            for term in guide.prohibited_terms:
                banned.setdefault(term.lower(), "style guide")

        if not banned:
            return []

        findings: list[Finding] = []
        for phrase, origin in banned.items():
            pattern = re.compile(rf"\b{re.escape(phrase)}\b", re.I)
            hits = [c for c in claims if pattern.search(c.verbatim)]
            if not hits:
                continue
            findings.append(
                Finding(
                    type=FindingType.STYLE_VIOLATION,
                    severity=Severity.MEDIUM,
                    title=f'Prohibited phrase: "{phrase}"',
                    description=(
                        f'The phrase "{phrase}" appears in {len(hits)} statement(s) but is '
                        f"prohibited by the {origin}. This is a commitment the agency has "
                        "already made on this client's behalf, so it is not a matter of "
                        "editorial preference."
                    ),
                    claim_ids=[c.id for c in hits],
                    locators=[c.locator for c in hits],
                    quotes=[c.verbatim for c in hits[:3]],
                    recommendation=(
                        f'Remove "{phrase}" and rewrite the sentence using approved language '
                        "from the client's brand kit."
                    ),
                    detector=self.name,
                )
            )
        return findings
