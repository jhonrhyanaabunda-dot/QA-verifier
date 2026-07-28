"""Contradiction detection.

Finds statements inside a single document that cannot both be true. This is the one
check that needs no external evidence at all — "203 horsepower" in paragraph 2 and
"225 horsepower" in paragraph 8 are mutually exclusive regardless of what any spec
sheet says, and at most one of them can survive publication.

Detection works over the *structured* numeric assertions produced during extraction
rather than over prose, which is what makes it exact: claims are grouped by (vehicle,
trim, attribute, unit) and any group holding two different values is a contradiction.
Grouping by trim matters — the LE and the XSE are allowed to differ, and flagging that
as a contradiction would train reviewers to ignore the detector.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Optional, Sequence

from app.domain.enums import FindingType, Severity
from app.domain.models import Claim, Finding, NumericAssertion

#: Values within this relative distance are treated as the same figure reported
#: at different precision (15.1 vs 15.13 cu-ft), not as a contradiction.
_PRECISION_TOLERANCE = 0.005

#: Pairs of mutually exclusive availability statements about the same feature.
_EXCLUSIVE_PAIRS = [
    (
        re.compile(r"\b(?:comes )?standard\b|\bincluded (?:on|with) (?:every|all)\b", re.I),
        re.compile(r"\boptional\b|\bavailable (?:as an option|for an additional)\b|\badd-on\b", re.I),
        "standard vs optional",
    ),
    (
        re.compile(r"\bin stock\b|\bavailable now\b|\bon (?:our|the) lot\b", re.I),
        re.compile(r"\bsold out\b|\bno longer available\b|\bby special order\b|\bdiscontinued\b", re.I),
        "in stock vs unavailable",
    ),
]


class ContradictionDetector:
    """Finds internally inconsistent statements in one document."""

    name = "contradiction"

    def detect(self, claims: Sequence[Claim]) -> list[Finding]:
        return self._numeric_contradictions(claims) + self._availability_contradictions(claims)

    # -- numeric -----------------------------------------------------------

    def _numeric_contradictions(self, claims: Sequence[Claim]) -> list[Finding]:
        # Grouped on model and trim but NOT model year, because prose routinely drops
        # the year after the first mention ("the Vertex Base returns…"). Year
        # compatibility is then checked pairwise: a 2024 figure and a 2026 figure are
        # not a contradiction, but a year-less figure can contradict either.
        groups: dict[tuple[str, str, str, str], list[tuple[Claim, NumericAssertion]]] = defaultdict(list)

        for claim in claims:
            for numeric in claim.numerics:
                key = (
                    self._model_key(claim),
                    self._trim_key(claim),
                    numeric.attribute,
                    (numeric.unit or "").lower(),
                )
                groups[key].append((claim, numeric))

        findings: list[Finding] = []
        for (subject, trim, attribute, unit), all_members in groups.items():
            if len(all_members) < 2:
                continue

            members = self._year_compatible(all_members)
            if len(members) < 2:
                continue

            distinct = self._distinct_values(members)
            if len(distinct) < 2:
                continue

            label = attribute.replace("_", " ")
            trim_text = f" ({trim} trim)" if trim else ""
            subject_text = subject if subject != "*" else "the vehicle described"
            values = ", ".join(
                f"{value:g}{' ' + unit if unit else ''}" for value in sorted(distinct)
            )

            involved = [claim for claim, _ in members]
            findings.append(
                Finding(
                    type=FindingType.CONTRADICTION,
                    severity=self._severity_for(attribute, involved),
                    title=f"Conflicting {label} for {subject_text}{trim_text}",
                    description=(
                        f"This document states {len(distinct)} different values for the "
                        f"{label} of {subject_text}{trim_text}: {values}. These cannot all be "
                        "correct. At most one figure can be published, and until the document "
                        "is reconciled every one of these statements is unreliable — a reader "
                        "who sees both loses confidence in the whole page."
                    ),
                    claim_ids=[claim.id for claim in involved],
                    locators=[claim.locator for claim in involved],
                    quotes=[claim.verbatim for claim in involved],
                    recommendation=(
                        f"Decide which {label} figure is correct against the official "
                        "specification, then make every mention in the document match it. "
                        "If the figures genuinely describe different trims or drivetrains, "
                        "state which configuration each one applies to."
                    ),
                    detector=self.name,
                )
            )
        return findings

    @staticmethod
    def _year_compatible(
        members: Sequence[tuple[Claim, NumericAssertion]],
    ) -> list[tuple[Claim, NumericAssertion]]:
        """The largest set of members that could all describe the same model year.

        Members with no stated year are compatible with everything. Where explicit
        years disagree, the most-represented year wins and the others are dropped —
        a statement about the previous generation is not a contradiction of one about
        the current car.
        """
        years = [
            claim.vehicle.year
            for claim, _ in members
            if claim.vehicle and claim.vehicle.year is not None
        ]
        if not years:
            return list(members)

        dominant = max(set(years), key=years.count)
        return [
            (claim, numeric)
            for claim, numeric in members
            if not claim.vehicle
            or claim.vehicle.year is None
            or claim.vehicle.year == dominant
        ]

    @staticmethod
    def _distinct_values(members: Sequence[tuple[Claim, NumericAssertion]]) -> list[float]:
        """Collapse values that differ only by reporting precision."""
        distinct: list[float] = []
        for _, numeric in members:
            if not any(
                abs(numeric.value - seen) <= max(abs(seen), 1.0) * _PRECISION_TOLERANCE
                for seen in distinct
            ):
                distinct.append(numeric.value)
        return distinct

    @staticmethod
    def _severity_for(attribute: str, claims: Sequence[Claim]) -> Severity:
        """A contradiction is at least as severe as the worst claim it involves."""
        worst = max((c.baseline_severity for c in claims), key=lambda s: s.rank)
        if attribute in {"price", "apr", "term_months", "mileage_allowance"}:
            return Severity.CRITICAL
        return worst

    # -- availability -------------------------------------------------------

    def _availability_contradictions(self, claims: Sequence[Claim]) -> list[Finding]:
        findings: list[Finding] = []

        for positive, negative, label in _EXCLUSIVE_PAIRS:
            asserts_positive = [c for c in claims if positive.search(c.verbatim)]
            asserts_negative = [c for c in claims if negative.search(c.verbatim)]
            if not asserts_positive or not asserts_negative:
                continue

            for left in asserts_positive:
                for right in asserts_negative:
                    if left.id == right.id:
                        continue
                    if not self._same_subject(left, right):
                        continue
                    findings.append(
                        Finding(
                            type=FindingType.CONTRADICTION,
                            severity=Severity.HIGH,
                            title=f"Conflicting {label} statements",
                            description=(
                                f"One statement describes this as {label.split(' vs ')[0]} "
                                f"while another describes it as {label.split(' vs ')[1]}. "
                                "Both cannot be true of the same feature or vehicle, and the "
                                "contradiction will read as either an error or a bait-and-switch."
                            ),
                            claim_ids=[left.id, right.id],
                            locators=[left.locator, right.locator],
                            quotes=[left.verbatim, right.verbatim],
                            recommendation=(
                                "Confirm the correct availability against the specification "
                                "or the live inventory feed, then remove or qualify the other "
                                "statement so the document says one thing."
                            ),
                            detector=self.name,
                        )
                    )
        return findings

    # -- keys --------------------------------------------------------------

    @staticmethod
    def _model_key(claim: Claim) -> str:
        """Make and model, ignoring year. '*' when no vehicle is named."""
        if claim.vehicle and claim.vehicle.make and claim.vehicle.model:
            return f"{claim.vehicle.make} {claim.vehicle.model}".strip().lower()
        return "*"

    @staticmethod
    def _subject_key(claim: Claim) -> str:
        """Full subject including year, used for the availability check."""
        if claim.vehicle and claim.vehicle.make and claim.vehicle.model:
            year = claim.vehicle.year or ""
            return f"{year} {claim.vehicle.make} {claim.vehicle.model}".strip().lower()
        return "*"

    @staticmethod
    def _trim_key(claim: Claim) -> str:
        return (claim.vehicle.trim or "").strip().lower() if claim.vehicle else ""

    @classmethod
    def _same_subject(cls, left: Claim, right: Claim) -> bool:
        left_key, right_key = cls._subject_key(left), cls._subject_key(right)
        # An unnamed subject is assumed to be the document's subject, so it can
        # conflict with a named one.
        return left_key == right_key or "*" in (left_key, right_key)


def _first_sentence(text: str) -> Optional[str]:  # pragma: no cover - display helper
    parts = text.split(".")
    return parts[0].strip() + "." if parts else None
