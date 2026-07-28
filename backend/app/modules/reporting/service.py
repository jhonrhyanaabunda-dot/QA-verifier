"""Reporting Engine.

Assembles the final `VerificationReport` and renders it into every export format.
Report assembly is deliberately thin — the summary arithmetic lives in
`domain/scoring.py` so it is unit-testable without constructing a report, and the
exporters are separate strategies so adding a format never touches this file.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Optional, Sequence

from app.core.errors import ExportError
from app.domain.enums import ExportFormat
from app.domain.models import (
    Finding,
    NormalizedDocument,
    TenantScope,
    Verdict,
    VerificationReport,
)
from app.domain.scoring import build_summary
from app.modules.evidence.service import EvidencePanel, EvidenceService
from app.modules.recommendation.service import RecommendationService, RemediationPlan
from app.modules.reporting.exporters.base import ExportResult, ReportExporter
from app.modules.reporting.exporters.csv_exporter import CSVExporter
from app.modules.reporting.exporters.json_exporter import JSONExporter
from app.modules.reporting.exporters.pdf_exporter import PDFExporter
from app.modules.reporting.exporters.xlsx_exporter import XLSXExporter

logger = logging.getLogger(__name__)


class ReportBundle:
    """A report plus the derived views the UI and exporters consume."""

    __slots__ = ("report", "plan", "evidence_panels", "degradations")

    def __init__(
        self,
        report: VerificationReport,
        plan: RemediationPlan,
        evidence_panels: list[EvidencePanel],
        degradations: list[str],
    ) -> None:
        self.report = report
        self.plan = plan
        self.evidence_panels = evidence_panels
        self.degradations = degradations


class ReportingService:
    """Builds reports and renders exports."""

    def __init__(
        self,
        *,
        evidence_service: EvidenceService,
        recommendation_service: Optional[RecommendationService] = None,
        exporters: Optional[Sequence[ReportExporter]] = None,
        engine_version: str = "1.0.0",
    ) -> None:
        self._evidence = evidence_service
        self._recommendations = recommendation_service or RecommendationService()
        self._exporters = list(exporters) if exporters else [
            JSONExporter(),
            CSVExporter(),
            XLSXExporter(),
            PDFExporter(),
        ]
        self._engine_version = engine_version

    def build(
        self,
        *,
        run_id: str,
        document: NormalizedDocument,
        scope: TenantScope,
        verdicts: Sequence[Verdict],
        findings: Sequence[Finding],
        as_of: date,
        degradations: Optional[Sequence[str]] = None,
    ) -> ReportBundle:
        summary = build_summary(verdicts, findings)
        report = VerificationReport(
            run_id=run_id,
            document=document,
            scope=scope,
            verdicts=list(verdicts),
            findings=list(findings),
            summary=summary,
            engine_version=self._engine_version,
        )
        plan = self._recommendations.build(verdicts=verdicts, findings=findings)
        panels = self._evidence.panels(verdicts, as_of=as_of)

        logger.info(
            "Report %s built: truth score %.2f, %d verdict(s), %d finding(s)",
            report.id,
            summary.truth_score,
            len(verdicts),
            len(findings),
        )
        return ReportBundle(report, plan, panels, list(degradations or []))

    # -- export ------------------------------------------------------------

    def export(
        self,
        bundle: ReportBundle,
        fmt: ExportFormat,
        *,
        include_evidence: bool = True,
        include_passing_claims: bool = True,
    ) -> ExportResult:
        exporter = next((e for e in self._exporters if e.format is fmt), None)
        if exporter is None:
            raise ExportError(
                f"No exporter registered for format '{fmt}'.",
                details={"available": [str(e.format) for e in self._exporters]},
            )
        return exporter.export(
            bundle,
            include_evidence=include_evidence,
            include_passing_claims=include_passing_claims,
        )

    @property
    def available_formats(self) -> list[ExportFormat]:
        return [e.format for e in self._exporters]
