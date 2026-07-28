"""JSON export.

The complete, lossless record of a verification run — every verdict, every evidence
excerpt, every policy note. This is the integration format: downstream CMS gates,
dashboards, and archival systems consume it, so it is the one export that never
abbreviates.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from app.domain.enums import ExportFormat, VerificationStatus
from app.modules.reporting.exporters.base import ExportResult

if TYPE_CHECKING:  # pragma: no cover
    from app.modules.reporting.service import ReportBundle


class JSONExporter:
    format = ExportFormat.JSON

    def export(
        self,
        bundle: "ReportBundle",
        *,
        include_evidence: bool = True,
        include_passing_claims: bool = True,
    ) -> ExportResult:
        report = bundle.report

        verdicts: list[dict[str, Any]] = []
        for verdict in report.verdicts:
            if not include_passing_claims and verdict.status is VerificationStatus.VERIFIED:
                continue
            payload = verdict.model_dump(mode="json")
            if not include_evidence:
                payload.pop("evidence", None)
            verdicts.append(payload)

        document = report.document.model_dump(mode="json")
        # Blocks are large and reconstructible from `raw_text`; keep the export
        # readable by carrying structure metadata rather than every block body.
        document["blocks"] = [
            {
                "index": block.index,
                "type": block.type.value,
                "section_path": block.section_path,
                "locator": block.human_locator,
            }
            for block in report.document.blocks
        ]

        data = {
            "schema": "automotive-truth-engine/report/v1",
            "report_id": report.id,
            "run_id": report.run_id,
            "engine_version": report.engine_version,
            "generated_at": report.generated_at.isoformat(),
            "review_status": report.review_status.value,
            "scope": report.scope.model_dump(mode="json"),
            "document": document,
            "summary": report.summary.model_dump(mode="json"),
            "verdicts": verdicts,
            "findings": [f.model_dump(mode="json") for f in report.findings],
            "remediation_plan": bundle.plan.model_dump(mode="json"),
            "evidence_panels": (
                [p.model_dump(mode="json") for p in bundle.evidence_panels]
                if include_evidence
                else []
            ),
            "degradations": bundle.degradations,
        }

        content = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
        return ExportResult(
            content=content,
            filename=f"ate-report-{report.id}.json",
            media_type="application/json",
        )
