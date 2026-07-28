"""Analysis module — public entry point.

Runs every cross-claim detector over a completed verification pass and returns a
deduplicated, severity-ordered finding list.

Detectors are independent and additive: adding one means constructing it here. A
detector that raises is logged and skipped rather than failing the run — losing one
class of finding is bad, losing the whole report is worse.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Sequence

from app.domain.enums import Severity
from app.domain.models import (
    Claim,
    Finding,
    NormalizedDocument,
    TenantScope,
    Verdict,
)
from app.modules.analysis.compliance import ComplianceAnalyzer
from app.modules.analysis.contradiction import ContradictionDetector
from app.modules.analysis.hallucination import HallucinationDetector
from app.modules.analysis.marketing import MarketingClaimValidator
from app.modules.analysis.outdated import OutdatedContentDetector
from app.modules.knowledge.repository import KnowledgeRepository

logger = logging.getLogger(__name__)


class AnalysisResult:
    __slots__ = ("findings", "degradations")

    def __init__(self, findings: list[Finding], degradations: list[str]) -> None:
        self.findings = findings
        self.degradations = degradations


class AnalysisService:
    """Coordinates every document-level detector."""

    def __init__(
        self,
        *,
        repository: KnowledgeRepository,
        current_model_year: int = 2026,
    ) -> None:
        self._repository = repository
        self._contradiction = ContradictionDetector()
        self._hallucination = HallucinationDetector(repository)
        self._outdated = OutdatedContentDetector(
            repository, current_model_year=current_model_year
        )
        self._marketing = MarketingClaimValidator(repository)
        self._compliance = ComplianceAnalyzer(repository)

    def analyze(
        self,
        *,
        document: NormalizedDocument,
        claims: Sequence[Claim],
        verdicts: Sequence[Verdict],
        scope: TenantScope,
        as_of: date,
    ) -> AnalysisResult:
        findings: list[Finding] = []
        degradations: list[str] = []

        def run(label: str, fn) -> None:  # noqa: ANN001
            try:
                findings.extend(fn())
            except Exception as exc:  # noqa: BLE001
                logger.exception("Detector '%s' failed", label)
                degradations.append(
                    f"The {label} detector failed ({exc.__class__.__name__}); that class of "
                    "finding is absent from this report and must be checked manually."
                )

        run("contradiction", lambda: self._contradiction.detect(claims))
        run(
            "hallucination",
            lambda: self._hallucination.detect(claims=claims, verdicts=verdicts, scope=scope),
        )
        run(
            "outdated content",
            lambda: self._outdated.detect(
                claims=claims, verdicts=verdicts, scope=scope, as_of=as_of
            ),
        )
        run(
            "marketing claim",
            lambda: self._marketing.detect(claims=claims, verdicts=verdicts, scope=scope),
        )
        run(
            "OEM compliance",
            lambda: self._compliance.detect(document=document, claims=claims, scope=scope),
        )

        return AnalysisResult(self._prioritize(self._dedupe(findings)), degradations)

    # -- post-processing ---------------------------------------------------

    @staticmethod
    def _dedupe(findings: Sequence[Finding]) -> list[Finding]:
        """Collapse findings that name the same issue at the same place.

        Detectors overlap by design — a fabricated horsepower figure is both a
        hallucination and a false specification. The report should say that once.
        """
        seen: dict[tuple, Finding] = {}
        for finding in findings:
            key = (finding.type, finding.title, tuple(sorted(finding.claim_ids)))
            existing = seen.get(key)
            if existing is None or finding.severity.rank > existing.severity.rank:
                seen[key] = finding
        return list(seen.values())

    @staticmethod
    def _prioritize(findings: Sequence[Finding]) -> list[Finding]:
        return sorted(
            findings,
            key=lambda f: (
                -f.severity.rank,
                f.type.value,
                f.title,
            ),
        )

    @staticmethod
    def critical_count(findings: Sequence[Finding]) -> int:
        return sum(1 for f in findings if f.severity is Severity.CRITICAL)
