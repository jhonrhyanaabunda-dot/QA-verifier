"""CSV export.

CSV cannot express three tables at once, so this exporter emits one file containing
clearly delimited sections (summary, claims, findings, remediation plan) rather than
silently dropping two of them. Spreadsheet users get everything in one place; anyone
needing true multi-sheet structure uses the XLSX export.
"""

from __future__ import annotations

import csv
import io
from typing import TYPE_CHECKING

from app.domain.enums import ExportFormat
from app.modules.reporting.exporters.base import (
    CLAIM_COLUMNS,
    FINDING_COLUMNS,
    PLAN_COLUMNS,
    ExportResult,
    claim_rows,
    finding_rows,
    plan_rows,
    summary_rows,
)

if TYPE_CHECKING:  # pragma: no cover
    from app.modules.reporting.service import ReportBundle


class CSVExporter:
    format = ExportFormat.CSV

    def export(
        self,
        bundle: "ReportBundle",
        *,
        include_evidence: bool = True,
        include_passing_claims: bool = True,
    ) -> ExportResult:
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")

        writer.writerow(["# AUTOMOTIVE TRUTH ENGINE — VERIFICATION REPORT"])
        writer.writerow([])
        writer.writerow(["## EXECUTIVE SUMMARY"])
        writer.writerow(["Metric", "Value"])
        for label, value in summary_rows(bundle):
            writer.writerow([label, value])

        writer.writerow([])
        writer.writerow(["## CLAIMS"])
        columns = [c for c in CLAIM_COLUMNS if include_evidence or not c.startswith("evidence")]
        writer.writerow(columns)
        for row in claim_rows(bundle, include_passing=include_passing_claims):
            writer.writerow([row.get(c, "") for c in columns])

        writer.writerow([])
        writer.writerow(["## FINDINGS"])
        writer.writerow(FINDING_COLUMNS)
        for row in finding_rows(bundle):
            writer.writerow([row.get(c, "") for c in FINDING_COLUMNS])

        writer.writerow([])
        writer.writerow(["## REMEDIATION PLAN"])
        writer.writerow(PLAN_COLUMNS)
        for row in plan_rows(bundle):
            writer.writerow([row.get(c, "") for c in PLAN_COLUMNS])

        # BOM so Excel opens UTF-8 correctly on Windows without a manual import step.
        content = ("﻿" + buffer.getvalue()).encode("utf-8")
        return ExportResult(
            content=content,
            filename=f"ate-report-{bundle.report.id}.csv",
            media_type="text/csv; charset=utf-8",
        )
