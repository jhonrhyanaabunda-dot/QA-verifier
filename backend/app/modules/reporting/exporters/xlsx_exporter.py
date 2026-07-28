"""Excel export.

Four sheets — Summary, Claims, Findings, Remediation — with frozen headers, autofilter,
and status colour coding, because this is the artefact QA specialists actually work in.
Requires `openpyxl`; without it the exporter raises a precise, actionable error rather
than silently producing a CSV with the wrong extension.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.core.errors import ExportError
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

#: Status → fill colour. Deliberately readable in greyscale print as well.
_STATUS_FILL = {
    "VERIFIED": "D4EDDA",
    "FALSE": "F8D7DA",
    "UNSUPPORTED": "FFF3CD",
    "OUTDATED": "FCE5CD",
    "AMBIGUOUS": "E2E3E5",
    "NEEDS_HUMAN_REVIEW": "D1ECF1",
}

_SEVERITY_FILL = {
    "CRITICAL": "F5C6CB",
    "HIGH": "FFE0B2",
    "MEDIUM": "FFF3CD",
    "LOW": "E8F5E9",
}


class XLSXExporter:
    format = ExportFormat.XLSX

    def export(
        self,
        bundle: "ReportBundle",
        *,
        include_evidence: bool = True,
        include_passing_claims: bool = True,
    ) -> ExportResult:
        try:
            from openpyxl import Workbook
            from openpyxl.styles import Alignment, Font, PatternFill
            from openpyxl.utils import get_column_letter
        except ImportError as exc:  # pragma: no cover - environment dependent
            raise ExportError(
                "Excel export requires openpyxl. Install it with: pip install openpyxl",
                details={"missing_package": "openpyxl"},
            ) from exc

        import io

        workbook = Workbook()
        header_font = Font(bold=True, color="FFFFFF")
        header_fill = PatternFill("solid", fgColor="1F2937")
        wrap = Alignment(vertical="top", wrap_text=True)

        def write_sheet(
            title: str, columns: list[str], rows: list[dict[str, Any]], widths: dict[str, int]
        ) -> Any:
            sheet = workbook.create_sheet(title)
            sheet.append([c.replace("_", " ").title() for c in columns])
            for cell in sheet[1]:
                cell.font = header_font
                cell.fill = header_fill
                cell.alignment = wrap
            for row in rows:
                sheet.append([row.get(c, "") for c in columns])
            sheet.freeze_panes = "A2"
            if rows:
                sheet.auto_filter.ref = (
                    f"A1:{get_column_letter(len(columns))}{len(rows) + 1}"
                )
            for index, column in enumerate(columns, start=1):
                sheet.column_dimensions[get_column_letter(index)].width = widths.get(column, 22)
            for row in sheet.iter_rows(min_row=2):
                for cell in row:
                    cell.alignment = wrap
            return sheet

        # --- Summary ---
        summary_sheet = workbook.active
        summary_sheet.title = "Summary"
        summary_sheet.append(["Metric", "Value"])
        for cell in summary_sheet[1]:
            cell.font = header_font
            cell.fill = header_fill
        for label, value in summary_rows(bundle):
            summary_sheet.append([label, value])
        summary_sheet.column_dimensions["A"].width = 32
        summary_sheet.column_dimensions["B"].width = 90
        for row in summary_sheet.iter_rows(min_row=2):
            row[1].alignment = wrap

        score = bundle.report.summary.truth_score
        score_cell = summary_sheet.cell(row=7, column=2)
        score_cell.font = Font(bold=True, size=14)
        score_cell.fill = PatternFill(
            "solid", fgColor="D4EDDA" if score >= 95 else "FFF3CD" if score >= 80 else "F8D7DA"
        )

        # --- Claims ---
        columns = [c for c in CLAIM_COLUMNS if include_evidence or not c.startswith("evidence")]
        claims = write_sheet(
            "Claims",
            columns,
            claim_rows(bundle, include_passing=include_passing_claims),
            {"claim": 60, "explanation": 80, "recommended_correction": 60, "missing_evidence": 50},
        )
        status_index = columns.index("status") + 1
        severity_index = columns.index("severity") + 1
        for row in claims.iter_rows(min_row=2):
            status = str(row[status_index - 1].value or "")
            if status in _STATUS_FILL:
                row[status_index - 1].fill = PatternFill("solid", fgColor=_STATUS_FILL[status])
            severity = str(row[severity_index - 1].value or "")
            if severity in _SEVERITY_FILL:
                row[severity_index - 1].fill = PatternFill(
                    "solid", fgColor=_SEVERITY_FILL[severity]
                )

        # --- Findings ---
        write_sheet(
            "Findings",
            FINDING_COLUMNS,
            finding_rows(bundle),
            {"description": 90, "recommendation": 70, "quotes": 50, "title": 45},
        )

        # --- Remediation ---
        write_sheet(
            "Remediation",
            PLAN_COLUMNS,
            plan_rows(bundle),
            {"reason": 90, "action": 80, "title": 45},
        )

        buffer = io.BytesIO()
        workbook.save(buffer)
        return ExportResult(
            content=buffer.getvalue(),
            filename=f"ate-report-{bundle.report.id}.xlsx",
            media_type=(
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            ),
        )
