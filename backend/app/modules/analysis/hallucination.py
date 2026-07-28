"""AI hallucination detection.

Catches fabrications: features that do not exist, colours and trims that were never
offered, packages nobody sells, awards nobody gave, prices nobody set, and capabilities
the vehicle does not have.

The detector works by *closed-world comparison*. For a vehicle whose specification pack
is loaded, the engine knows the complete set of trims, exterior colours, and packages.
A named entity of one of those kinds that is absent from the complete set is a
fabrication — not merely unverified. That distinction matters: "unsupported" tells a
writer to find a source, "fabricated" tells them to delete the sentence.

Where the closed world is unknown (no spec pack loaded), the detector stays silent and
lets the ordinary `UNSUPPORTED` path handle it. Claiming a fabrication without knowing
the full option list would be exactly the kind of confident guess this platform exists
to prevent.
"""

from __future__ import annotations

import re
from typing import Optional, Sequence

from app.core.errors import CrossTenantAccessError
from app.domain.enums import (
    ClaimCategory,
    FindingType,
    HallucinationKind,
    Severity,
    VerificationStatus,
)
from app.domain.models import Claim, Finding, TenantScope, Verdict
from app.domain.text import AWARD_PATTERNS, find_patterns
from app.modules.knowledge.repository import KnowledgeRepository

#: Paint names almost always end in a finish word, which is a far more reliable
#: signal than trying to enumerate colour words — real names like "Midnight Sapphire
#: Pearl" or "Wind Chill Pearl" contain no basic colour term at all.
_COLOR_SUFFIX = re.compile(
    r"\b((?:[A-Z][A-Za-z-]+\s+){1,3}"
    r"(?:Pearl|Metallic|Mica|Pearlcoat|Clearcoat|Tricoat|Gloss|Matte))\b"
)

#: "available in A, B, and C" — the enumeration that follows is a colour list.
_COLOR_ENUMERATION = re.compile(
    r"(?:available|offered|comes?|finished|painted)\s+in\s+(?P<list>[^.;]+)", re.I
)

_TRIM_SUFFIX = re.compile(r"\b(?P<trim>[A-Z][A-Za-z0-9-]+)\s+trim\b")
_PACKAGE_PHRASE = re.compile(r"\b((?:[A-Z][A-Za-z0-9-]+\s+){1,3}Package)\b")

#: Words that follow a model name without being a trim.
_NOT_A_TRIM = {
    "the", "and", "or", "is", "are", "was", "were", "has", "have", "in", "at", "for",
    "with", "to", "of", "on", "review", "lineup", "models", "trims", "family", "range",
    "remains", "delivers", "offers", "includes", "seats", "starts", "comes", "gets",
    "produces", "returns", "can", "will", "also", "now", "today", "here", "base",
}


class HallucinationDetector:
    """Closed-world fabrication detection against the OEM specification packs."""

    name = "hallucination"

    def __init__(self, repository: KnowledgeRepository) -> None:
        self._repository = repository

    def detect(
        self,
        *,
        claims: Sequence[Claim],
        verdicts: Sequence[Verdict],
        scope: TenantScope,
    ) -> list[Finding]:
        findings: list[Finding] = []
        by_claim = {v.claim_id: v for v in verdicts}

        findings.extend(self._false_specifications(claims, by_claim))
        findings.extend(self._invented_awards(claims, by_claim))

        for claim in claims:
            vehicle = claim.vehicle
            if not (vehicle and vehicle.is_resolvable):
                continue
            try:
                known_trims = self._repository.known_trims(
                    scope, make=vehicle.make or "", model=vehicle.model or ""
                )
                known_colors = self._repository.known_colors(
                    scope, make=vehicle.make or "", model=vehicle.model or ""
                )
                known_packages = self._repository.known_packages(
                    scope, make=vehicle.make or "", model=vehicle.model or ""
                )
            except CrossTenantAccessError:
                # The content names a vehicle from a brand this dealer does not sell.
                # That is a scoping problem reported elsewhere, not a hallucination.
                continue

            findings.extend(self._invalid_colors(claim, known_colors))
            findings.extend(self._wrong_trims(claim, known_trims))
            findings.extend(self._fabricated_packages(claim, known_packages))

        return findings

    # -- specification fabrication -----------------------------------------

    def _false_specifications(
        self, claims: Sequence[Claim], by_claim: dict[str, Verdict]
    ) -> list[Finding]:
        """A spec figure contradicted by an official record is a fabricated number."""
        findings: list[Finding] = []
        spec_categories = {
            ClaimCategory.HORSEPOWER,
            ClaimCategory.TORQUE,
            ClaimCategory.FUEL_ECONOMY,
            ClaimCategory.TOWING,
            ClaimCategory.DIMENSIONS,
            ClaimCategory.VEHICLE_SPECIFICATION,
            ClaimCategory.ENGINE,
        }

        for claim in claims:
            verdict = by_claim.get(claim.id)
            if verdict is None or verdict.status is not VerificationStatus.FALSE:
                continue
            if claim.category not in spec_categories and claim.category is not ClaimCategory.PRICING:
                continue

            kind = (
                HallucinationKind.FALSE_PRICING
                if claim.category is ClaimCategory.PRICING
                else HallucinationKind.INCORRECT_SPECIFICATION
            )
            findings.append(
                Finding(
                    type=FindingType.HALLUCINATION,
                    severity=verdict.severity,
                    title=f"Fabricated figure: {claim.category.value.replace('_', ' ').lower()}",
                    description=(
                        f"The statement asserts a figure that the official record directly "
                        f"contradicts. {verdict.explanation} A number that appears nowhere in "
                        "the source data was introduced somewhere between research and draft; "
                        "treat the surrounding paragraph as suspect and re-check it."
                    ),
                    claim_ids=[claim.id],
                    locators=[claim.locator],
                    quotes=[claim.verbatim],
                    recommendation=verdict.recommended_correction
                    or "Replace the figure with the value from the official specification.",
                    hallucination_kind=kind,
                    evidence=list(verdict.evidence),
                    detector=self.name,
                )
            )
        return findings

    # -- closed-world entity checks ----------------------------------------

    def _invalid_colors(self, claim: Claim, known_colors: set[str]) -> list[Finding]:
        if not known_colors:
            return []
        if claim.category not in (ClaimCategory.EXTERIOR, ClaimCategory.VEHICLE_SPECIFICATION):
            return []

        normalized = {c.lower() for c in known_colors}
        findings: list[Finding] = []

        for phrase in self._candidate_color_names(claim.verbatim, normalized):
            if phrase.lower() in normalized:
                continue
            findings.append(
                Finding(
                    type=FindingType.HALLUCINATION,
                    severity=Severity.HIGH,
                    title=f'Exterior colour "{phrase}" is not offered',
                    description=(
                        f'The content names "{phrase}" as an exterior colour for the '
                        f"{claim.vehicle}. That name does not appear anywhere in the "
                        "manufacturer's colour list for this vehicle, which the engine holds "
                        f"in full: {', '.join(sorted(known_colors))}. A shopper who requests "
                        "this colour cannot be sold one."
                    ),
                    claim_ids=[claim.id],
                    locators=[claim.locator],
                    quotes=[phrase],
                    recommendation=(
                        "Replace with an actual colour name from the manufacturer's list, or "
                        "remove the colour reference."
                    ),
                    hallucination_kind=HallucinationKind.INVALID_COLOR,
                    detector=self.name,
                )
            )
        return findings

    @staticmethod
    def _candidate_color_names(text: str, known: set[str]) -> list[str]:
        """Colour names asserted by a sentence.

        Two complementary signals: a finish suffix ("… Pearl", "… Metallic"), and the
        items of an "available in A, B, and C" enumeration. The enumeration path is
        what catches an invented name with no finish word, and it is safe because any
        item that *is* a real colour gets filtered out by the caller.
        """
        candidates: list[str] = []
        seen: set[str] = set()

        def push(value: str) -> None:
            value = value.strip().strip(".,;")
            if len(value.split()) < 2 or len(value) > 60:
                return
            if not value[:1].isupper():
                return
            if value.lower() in seen:
                return
            seen.add(value.lower())
            candidates.append(value)

        for match in _COLOR_SUFFIX.finditer(text):
            push(match.group(1))

        enumeration = _COLOR_ENUMERATION.search(text)
        if enumeration:
            items = re.split(r",\s*|\s+and\s+|\s*/\s*", enumeration.group("list"))
            # Only treat the enumeration as colours when at least one item is a
            # colour we recognise; otherwise it is some other list entirely.
            if any(i.strip().strip(".,;").lower() in known for i in items):
                for item in items:
                    push(item)

        return candidates

    def _wrong_trims(self, claim: Claim, known_trims: set[str]) -> list[Finding]:
        """Flag trim names that do not exist in the manufacturer's lineup.

        Reads the trim from the sentence rather than from the parsed vehicle: the
        parser deliberately refuses to attach an unrecognised trim to a claim (so it
        is never checked against specifications that cannot exist), which means a
        fabricated trim only survives in the raw text.
        """
        if not known_trims:
            return []

        normalized = {t.lower() for t in known_trims}
        model = (claim.vehicle.model if claim.vehicle else None) or ""
        candidates: set[str] = set()

        for match in _TRIM_SUFFIX.finditer(claim.verbatim):
            candidates.add(match.group("trim"))

        if model:
            after_model = re.compile(
                rf"\b{re.escape(model)}\s+(?P<trim>[A-Z][A-Za-z0-9-]+)\b"
            )
            for match in after_model.finditer(claim.verbatim):
                candidates.add(match.group("trim"))

        unknown = [
            c
            for c in candidates
            if c.lower() not in normalized
            and c.lower() not in _NOT_A_TRIM
            and c.lower() != model.lower()
        ]
        if not unknown:
            return []

        trim = unknown[0]
        return [
            Finding(
                type=FindingType.HALLUCINATION,
                severity=Severity.HIGH,
                title=f'Trim "{trim}" does not exist for this vehicle',
                description=(
                    f'The content refers to a "{trim}" trim of the '
                    f"{claim.vehicle.make if claim.vehicle else ''} "
                    f"{model or 'vehicle'}".rstrip()
                    + ". The manufacturer's lineup for this vehicle is "
                    + f"{', '.join(sorted(known_trims))}, which does not include it. Every "
                    "specification attributed to this trim is therefore also unfounded, "
                    "and a shopper who asks for it cannot be sold one."
                ),
                claim_ids=[claim.id],
                locators=[claim.locator],
                quotes=[claim.verbatim],
                recommendation=(
                    f"Use one of the real trim names ({', '.join(sorted(known_trims))}) and "
                    "re-verify the specifications attributed to it."
                ),
                hallucination_kind=HallucinationKind.WRONG_TRIM_NAME,
                detector=self.name,
            )
        ]

    def _fabricated_packages(self, claim: Claim, known_packages: set[str]) -> list[Finding]:
        if not known_packages:
            return []
        normalized = {p.lower() for p in known_packages}
        findings: list[Finding] = []

        for match in _PACKAGE_PHRASE.finditer(claim.verbatim):
            phrase = match.group(1).strip()
            if phrase.lower() in normalized:
                continue
            findings.append(
                Finding(
                    type=FindingType.HALLUCINATION,
                    severity=Severity.HIGH,
                    title=f'Package "{phrase}" does not exist',
                    description=(
                        f'The content offers a "{phrase}". Neither the manufacturer\'s factory '
                        "package list for this vehicle nor the dealer's own installed-package "
                        f"list contains it. Known packages are: {', '.join(sorted(known_packages))}. "
                        "Advertising a package that cannot be ordered is a direct customer-"
                        "facing failure."
                    ),
                    claim_ids=[claim.id],
                    locators=[claim.locator],
                    quotes=[phrase],
                    recommendation=(
                        "Replace with a real factory or dealer-installed package, or remove "
                        "the reference."
                    ),
                    hallucination_kind=HallucinationKind.FABRICATED_PACKAGE,
                    detector=self.name,
                )
            )
        return findings

    # -- awards -------------------------------------------------------------

    def _invented_awards(
        self, claims: Sequence[Claim], by_claim: dict[str, Verdict]
    ) -> list[Finding]:
        """An award reference with no substantiating record is treated as invented.

        Awards are unusually prone to fabrication because they are easy to write and
        sound authoritative. The bar is a citable, dated record — nothing less.
        """
        findings: list[Finding] = []
        for claim in claims:
            hits = find_patterns(claim.verbatim, AWARD_PATTERNS)
            if not hits:
                continue
            verdict = by_claim.get(claim.id)
            if verdict and verdict.status is VerificationStatus.VERIFIED:
                continue

            findings.append(
                Finding(
                    type=FindingType.HALLUCINATION,
                    severity=Severity.CRITICAL,
                    title="Award or third-party rating claim with no source",
                    description=(
                        f"The content cites an award, rating, or third-party accolade "
                        f'("{hits[0]}") that no trusted source in scope substantiates. Award '
                        "claims are legally sensitive: they must name the awarding body, the "
                        "exact award, the model year it applies to, and the date it was given. "
                        "Without a record, this must be treated as fabricated."
                    ),
                    claim_ids=[claim.id],
                    locators=[claim.locator],
                    quotes=[claim.verbatim],
                    recommendation=(
                        "Remove the award claim, or add the awarding organisation, the exact "
                        "award name, the applicable model year, and the award date — then "
                        "load that record into the knowledge base so it can be verified."
                    ),
                    hallucination_kind=HallucinationKind.INVENTED_AWARD,
                    evidence=list(verdict.evidence) if verdict else [],
                    detector=self.name,
                )
            )
        return findings
