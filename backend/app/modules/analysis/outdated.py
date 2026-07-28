"""Outdated-content detection.

Automotive content decays on a schedule nothing else in marketing does: model years
roll over annually, incentives expire monthly, and product names are superseded
between generations. Content that was accurate when written becomes wrong on a date
nobody remembers.

Four signals:

1. **Stale model years** — a vehicle reference two or more years behind the current
   model year, in content presented as current.
2. **Expired offers** — verdicts the policy already resolved to `OUTDATED` because
   their supporting record fell outside its validity window.
3. **Discontinued products** — trims and models the specification pack marks
   `discontinued`.
4. **Legacy terminology** — product names the OEM terminology pack marks as superseded.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Optional, Sequence

from app.core.errors import CrossTenantAccessError
from app.domain.enums import ClaimFamily, FindingType, Severity, VerificationStatus
from app.domain.models import Claim, Finding, TenantScope, Verdict
from app.modules.knowledge.repository import KnowledgeRepository

#: Terminology whose usage note marks it as superseded.
_SUPERSEDED_MARKERS = re.compile(
    r"\bsuperseded\b|\bdo not use\b|\bno longer\b|\bformer\b|\bdiscontinued\b|\breplaced by\b",
    re.I,
)

#: Time-sensitive framing that makes a stale reference actively misleading.
_CURRENCY_LANGUAGE = re.compile(
    r"\b(?:all[- ]new|newest|latest|this year'?s|current(?:ly)?|now available|just arrived|"
    r"brand[- ]new|redesigned for)\b",
    re.I,
)


class OutdatedContentDetector:
    """Flags content that has aged out of accuracy."""

    name = "outdated"

    def __init__(
        self,
        repository: KnowledgeRepository,
        *,
        current_model_year: int = 2026,
    ) -> None:
        self._repository = repository
        self._current_model_year = current_model_year

    def detect(
        self,
        *,
        claims: Sequence[Claim],
        verdicts: Sequence[Verdict],
        scope: TenantScope,
        as_of: date,
    ) -> list[Finding]:
        by_claim = {v.claim_id: v for v in verdicts}
        findings: list[Finding] = []

        findings.extend(self._stale_model_years(claims))
        findings.extend(self._expired_offers(claims, by_claim, as_of))
        findings.extend(self._discontinued_products(claims, scope))
        findings.extend(self._legacy_terminology(claims, scope))
        return findings

    # -- model years -------------------------------------------------------

    def _stale_model_years(self, claims: Sequence[Claim]) -> list[Finding]:
        stale: dict[int, list[Claim]] = {}
        for claim in claims:
            year = claim.vehicle.year if claim.vehicle else None
            if year is None or claim.category.family is not ClaimFamily.VEHICLE:
                continue
            if year < self._current_model_year - 1:
                stale.setdefault(year, []).append(claim)

        findings: list[Finding] = []
        for year, group in sorted(stale.items()):
            presented_as_current = any(_CURRENCY_LANGUAGE.search(c.verbatim) for c in group)
            findings.append(
                Finding(
                    type=FindingType.OUTDATED_CONTENT,
                    severity=Severity.HIGH if presented_as_current else Severity.MEDIUM,
                    title=f"Content describes the {year} model year",
                    description=(
                        f"{len(group)} statement(s) describe {year} vehicles while the current "
                        f"model year is {self._current_model_year}. Specifications, standard "
                        "equipment, and pricing change between model years, so these figures "
                        "may no longer describe anything a shopper can buy."
                        + (
                            " The copy also uses present-tense currency language "
                            '("all-new", "latest", "now available"), which presents '
                            "superseded information as current."
                            if presented_as_current
                            else ""
                        )
                    ),
                    claim_ids=[c.id for c in group],
                    locators=[c.locator for c in group],
                    quotes=[c.verbatim for c in group[:4]],
                    recommendation=(
                        f"Update the references to the {self._current_model_year} model year "
                        "and re-verify every specification against that year's records. If the "
                        "article is deliberately historical, say so explicitly in the copy."
                    ),
                    detector=self.name,
                )
            )
        return findings

    # -- offers ------------------------------------------------------------

    def _expired_offers(
        self, claims: Sequence[Claim], by_claim: dict[str, Verdict], as_of: date
    ) -> list[Finding]:
        expired = [
            (claim, by_claim[claim.id])
            for claim in claims
            if claim.id in by_claim
            and by_claim[claim.id].status is VerificationStatus.OUTDATED
            and claim.category.family is ClaimFamily.COMMERCIAL
        ]
        if not expired:
            return []

        return [
            Finding(
                type=FindingType.OUTDATED_CONTENT,
                severity=Severity.CRITICAL,
                title="Expired offer terms are still published",
                description=(
                    f"{len(expired)} advertised offer term(s) rest on records that were not in "
                    f"force on {as_of.isoformat()}. Publishing an offer after its window has "
                    "closed is an advertising compliance failure, not a freshness issue: a "
                    "customer can arrive expecting terms the dealership can no longer honour."
                ),
                claim_ids=[claim.id for claim, _ in expired],
                locators=[claim.locator for claim, _ in expired],
                quotes=[claim.verbatim for claim, _ in expired[:4]],
                recommendation=(
                    "Replace every expired figure with the current offer from the client's "
                    "offer sheet, together with its disclaimer and its new end date. If no "
                    "current offer exists, remove the offer section entirely."
                ),
                evidence=[e for _, verdict in expired for e in verdict.evidence][:6],
                detector=self.name,
            )
        ]

    # -- discontinued products ---------------------------------------------

    def _discontinued_products(
        self, claims: Sequence[Claim], scope: TenantScope
    ) -> list[Finding]:
        findings: list[Finding] = []
        seen: set[str] = set()

        for claim in claims:
            vehicle = claim.vehicle
            if not (vehicle and vehicle.is_resolvable):
                continue
            key = f"{vehicle.make} {vehicle.model}".lower()
            if key in seen:
                continue
            try:
                packs = self._repository.spec_packs_for_model(
                    scope, make=vehicle.make or "", model=vehicle.model or ""
                )
            except CrossTenantAccessError:
                continue
            if not packs:
                continue
            seen.add(key)

            discontinued = [p for p in packs if p.status == "discontinued"]
            if not discontinued or any(p.status == "current" for p in packs):
                continue

            pack = discontinued[-1]
            findings.append(
                Finding(
                    type=FindingType.OUTDATED_CONTENT,
                    severity=Severity.HIGH,
                    title=f"{vehicle.make} {vehicle.model} is discontinued",
                    description=(
                        f"The {vehicle.make} {vehicle.model} is recorded as discontinued"
                        + (
                            f" after the {pack.discontinued_after} model year."
                            if pack.discontinued_after
                            else "."
                        )
                        + " Promoting a discontinued vehicle as available generates leads the "
                        "dealership cannot fulfil from new inventory."
                    ),
                    claim_ids=[claim.id],
                    locators=[claim.locator],
                    quotes=[claim.verbatim],
                    recommendation=(
                        "Reposition the content around the successor model or the pre-owned "
                        "inventory, and make the vehicle's availability explicit."
                    ),
                    detector=self.name,
                )
            )
        return findings

    # -- terminology --------------------------------------------------------

    def _legacy_terminology(
        self, claims: Sequence[Claim], scope: TenantScope
    ) -> list[Finding]:
        pack = self._repository.brand_pack(scope)
        if pack is None:
            return []

        findings: list[Finding] = []
        for entry in pack.terminology:
            note = entry.usage_note or ""
            if not _SUPERSEDED_MARKERS.search(note):
                continue
            for variant in entry.incorrect_variants:
                pattern = re.compile(rf"\b{re.escape(variant)}\b", re.I)
                hits = [c for c in claims if pattern.search(c.verbatim)]
                if not hits:
                    continue
                findings.append(
                    Finding(
                        type=FindingType.OUTDATED_CONTENT,
                        severity=Severity.MEDIUM,
                        title=f'Superseded product name "{variant}"',
                        description=(
                            f'The content uses "{variant}", which the {pack.brand} terminology '
                            f'record supersedes in favour of "{entry.official}". {note} Using a '
                            "retired product name dates the content and can misdescribe what "
                            "the current vehicle actually has."
                        ),
                        claim_ids=[c.id for c in hits],
                        locators=[c.locator for c in hits],
                        quotes=[c.verbatim for c in hits[:3]],
                        recommendation=(
                            f'Replace "{variant}" with "{entry.official}" and confirm the '
                            "feature description matches the current system."
                        ),
                        detector=self.name,
                    )
                )
        return findings
