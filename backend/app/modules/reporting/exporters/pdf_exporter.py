"""PDF export.

The circulation format: a QA sign-off document a specialist can attach to a ticket or
hand to a client. Structured as executive summary → publication decision → remediation
plan → blocking claims with evidence → findings → appendix.

Uses ReportLab. Rather than fail outright when ReportLab is absent, the exporter falls
back to a self-contained, print-ready HTML rendering with the same content and a clear
note about why. A reviewer who needs the report at 6pm should get the report.
"""

from __future__ import annotations

import html
import io
from typing import TYPE_CHECKING, Any

from app.domain.enums import ExportFormat, Severity, VerificationStatus
from app.modules.reporting.exporters.base import ExportResult, summary_rows

if TYPE_CHECKING:  # pragma: no cover
    from app.modules.reporting.service import ReportBundle

_STATUS_COLOR = {
    VerificationStatus.VERIFIED: "#15803d",
    VerificationStatus.FALSE: "#b91c1c",
    VerificationStatus.UNSUPPORTED: "#b45309",
    VerificationStatus.OUTDATED: "#c2410c",
    VerificationStatus.AMBIGUOUS: "#4b5563",
    VerificationStatus.NEEDS_HUMAN_REVIEW: "#0e7490",
}


class PDFExporter:
    format = ExportFormat.PDF

    def export(
        self,
        bundle: "ReportBundle",
        *,
        include_evidence: bool = True,
        include_passing_claims: bool = True,
    ) -> ExportResult:
        try:
            return self._reportlab(
                bundle,
                include_evidence=include_evidence,
                include_passing_claims=include_passing_claims,
            )
        except ImportError:
            content = self._html_fallback(
                bundle,
                include_evidence=include_evidence,
                include_passing_claims=include_passing_claims,
            )
            return ExportResult(
                content=content.encode("utf-8"),
                filename=f"ate-report-{bundle.report.id}.html",
                media_type="text/html; charset=utf-8",
            )

    # -- ReportLab ---------------------------------------------------------

    def _reportlab(
        self,
        bundle: "ReportBundle",
        *,
        include_evidence: bool,
        include_passing_claims: bool,
    ) -> ExportResult:
        from reportlab.lib import colors  # type: ignore
        from reportlab.lib.enums import TA_LEFT
        from reportlab.lib.pagesizes import LETTER
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import inch
        from reportlab.platypus import (
            KeepTogether,
            PageBreak,
            Paragraph,
            SimpleDocTemplate,
            Spacer,
            Table,
            TableStyle,
        )

        report = bundle.report
        summary = report.summary
        buffer = io.BytesIO()
        document = SimpleDocTemplate(
            buffer,
            pagesize=LETTER,
            title=f"ATE Verification Report — {report.document.title}",
            author="Automotive Truth Engine",
            leftMargin=0.75 * inch,
            rightMargin=0.75 * inch,
            topMargin=0.75 * inch,
            bottomMargin=0.75 * inch,
        )

        styles = getSampleStyleSheet()
        body = ParagraphStyle(
            "ATEBody", parent=styles["BodyText"], fontSize=9.5, leading=13, alignment=TA_LEFT
        )
        small = ParagraphStyle("ATESmall", parent=body, fontSize=8, leading=10.5,
                               textColor=colors.HexColor("#4b5563"))
        h1 = ParagraphStyle("ATEH1", parent=styles["Heading1"], fontSize=18, spaceAfter=4)
        h2 = ParagraphStyle("ATEH2", parent=styles["Heading2"], fontSize=13, spaceBefore=14)
        h3 = ParagraphStyle("ATEH3", parent=styles["Heading3"], fontSize=10.5, spaceBefore=8)

        story: list[Any] = []

        story.append(Paragraph("Automotive Truth Engine", h1))
        story.append(Paragraph("Pre-publication verification report", small))
        story.append(Spacer(1, 10))
        story.append(Paragraph(_esc(report.document.title or "Untitled document"), h2))
        story.append(
            Paragraph(
                f"{_esc(report.scope.dealer_name)} · {_esc(report.scope.brand)} · "
                f"{report.document.content_type.value.replace('_', ' ').title()}",
                small,
            )
        )
        story.append(Spacer(1, 12))

        # --- Publication decision -----------------------------------------
        decision_color = (
            colors.HexColor("#15803d")
            if summary.truth_score >= 95
            else colors.HexColor("#b45309")
            if summary.truth_score >= 80
            else colors.HexColor("#b91c1c")
        )
        decision = Table(
            [
                [
                    Paragraph(f"<b>Truth Score</b><br/><font size=20>{summary.truth_score:.1f}</font> / 100", body),
                    Paragraph(f"<b>{_esc(summary.publication_recommendation)}</b>", body),
                ]
            ],
            colWidths=[1.6 * inch, 5.15 * inch],
        )
        decision.setStyle(
            TableStyle(
                [
                    ("BOX", (0, 0), (-1, -1), 1.2, decision_color),
                    ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e5e7eb")),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 10),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                    ("TOPPADDING", (0, 0), (-1, -1), 10),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
                ]
            )
        )
        story.append(decision)

        # --- Executive summary --------------------------------------------
        story.append(Paragraph("Executive summary", h2))
        story.append(
            self._grid(
                [[Paragraph(f"<b>{_esc(str(k))}</b>", small), Paragraph(_esc(str(v)), small)]
                 for k, v in summary_rows(bundle)],
                colWidths=[2.1 * inch, 4.65 * inch],
                Table=Table,
                TableStyle=TableStyle,
                colors=colors,
            )
        )

        # --- Remediation plan ---------------------------------------------
        if bundle.plan.items:
            story.append(Paragraph("Remediation plan", h2))
            story.append(Paragraph(_esc(bundle.plan.summary), body))
            story.append(Spacer(1, 6))
            rows = [[Paragraph("<b>#</b>", small), Paragraph("<b>Gate</b>", small),
                     Paragraph("<b>Item</b>", small), Paragraph("<b>Action</b>", small)]]
            for item in bundle.plan.items[:40]:
                rows.append(
                    [
                        Paragraph(str(item.order), small),
                        Paragraph(
                            "<b>BLOCK</b>" if item.blocking else "advisory",
                            small,
                        ),
                        Paragraph(f"<b>{_esc(item.title)}</b><br/>{_esc(item.reason[:320])}", small),
                        Paragraph(_esc(item.action[:320]), small),
                    ]
                )
            story.append(
                self._grid(
                    rows,
                    colWidths=[0.3 * inch, 0.6 * inch, 3.15 * inch, 2.7 * inch],
                    Table=Table,
                    TableStyle=TableStyle,
                    colors=colors,
                    header=True,
                )
            )

        # --- Claims -------------------------------------------------------
        story.append(PageBreak())
        story.append(Paragraph("Claim-by-claim verification", h2))

        verdicts = [
            v
            for v in sorted(report.verdicts, key=lambda v: (-v.severity.rank, v.status.value))
            if include_passing_claims or v.status is not VerificationStatus.VERIFIED
        ]
        if not verdicts:
            story.append(Paragraph("No claims were extracted from this document.", body))

        for verdict in verdicts:
            colour = _STATUS_COLOR.get(verdict.status, "#374151")
            block: list[Any] = [
                Paragraph(
                    f'<font color="{colour}"><b>{verdict.status.value}</b></font> · '
                    f"{verdict.severity.value} · confidence {verdict.confidence:.2f} · "
                    f"{_esc(verdict.category.value.replace('_', ' ').title())}",
                    h3,
                ),
                Paragraph(f"<b>Claim:</b> {_esc(verdict.claim_text)}", body),
            ]
            if verdict.claim_locator:
                block.append(Paragraph(f"Location: {_esc(verdict.claim_locator)}", small))
            block.append(Paragraph(f"<b>Assessment:</b> {_esc(verdict.explanation)}", body))
            if verdict.trusted_source:
                block.append(
                    Paragraph(
                        f"<b>Trusted source:</b> {_esc(verdict.trusted_source.value)}", small
                    )
                )
            if include_evidence and verdict.evidence:
                for item in verdict.evidence[:4]:
                    block.append(
                        Paragraph(
                            f"<b>Evidence</b> [{_esc(item.record_id)}] {_esc(item.title)} — "
                            f"“{_esc(item.excerpt[:400])}” <i>({_esc(item.locator)})</i>",
                            small,
                        )
                    )
            if verdict.missing_evidence:
                block.append(
                    Paragraph(
                        "<b>Missing evidence:</b> " + _esc("; ".join(verdict.missing_evidence)),
                        small,
                    )
                )
            if verdict.recommended_correction:
                block.append(
                    Paragraph(
                        f"<b>Recommended correction:</b> {_esc(verdict.recommended_correction)}",
                        body,
                    )
                )
            block.append(Spacer(1, 9))
            story.append(KeepTogether(block))

        # --- Findings ------------------------------------------------------
        if report.findings:
            story.append(PageBreak())
            story.append(Paragraph("Document-level findings", h2))
            for finding in report.findings:
                story.append(
                    KeepTogether(
                        [
                            Paragraph(
                                f"<b>{_esc(finding.title)}</b> — {finding.severity.value} · "
                                f"{finding.type.value.replace('_', ' ').title()}",
                                h3,
                            ),
                            Paragraph(_esc(finding.description), body),
                            Paragraph(
                                f"<b>Recommendation:</b> {_esc(finding.recommendation)}", body
                            ),
                            Paragraph(
                                "Locations: " + _esc(", ".join(finding.locators) or "document-wide"),
                                small,
                            ),
                            Spacer(1, 8),
                        ]
                    )
                )

        if bundle.degradations:
            story.append(Paragraph("Coverage caveats", h2))
            for note in bundle.degradations:
                story.append(Paragraph(f"• {_esc(note)}", small))

        story.append(Spacer(1, 14))
        story.append(
            Paragraph(
                f"Report {report.id} · run {report.run_id} · engine {report.engine_version} · "
                f"generated {report.generated_at.isoformat()}",
                small,
            )
        )

        document.build(story)
        return ExportResult(
            content=buffer.getvalue(),
            filename=f"ate-report-{report.id}.pdf",
            media_type="application/pdf",
        )

    @staticmethod
    def _grid(rows, *, colWidths, Table, TableStyle, colors, header: bool = False):  # noqa: ANN001,N803
        table = Table(rows, colWidths=colWidths, repeatRows=1 if header else 0)
        style = [
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#e5e7eb")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]
        if header:
            style.append(("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f3f4f6")))
        table.setStyle(TableStyle(style))
        return table

    # -- HTML fallback -----------------------------------------------------

    def _html_fallback(
        self,
        bundle: "ReportBundle",
        *,
        include_evidence: bool,
        include_passing_claims: bool,
    ) -> str:
        report = bundle.report
        summary = report.summary

        def verdict_html(verdict) -> str:  # noqa: ANN001
            colour = _STATUS_COLOR.get(verdict.status, "#374151")
            evidence = ""
            if include_evidence and verdict.evidence:
                evidence = "".join(
                    f'<div class="ev"><b>[{_esc(e.record_id)}]</b> {_esc(e.title)} — '
                    f"“{_esc(e.excerpt[:400])}” <i>({_esc(e.locator)})</i></div>"
                    for e in verdict.evidence[:4]
                )
            correction = (
                f'<p class="fix"><b>Recommended correction:</b> '
                f"{_esc(verdict.recommended_correction)}</p>"
                if verdict.recommended_correction
                else ""
            )
            missing = (
                f'<p class="small"><b>Missing evidence:</b> '
                f'{_esc("; ".join(verdict.missing_evidence))}</p>'
                if verdict.missing_evidence
                else ""
            )
            return f"""
            <article class="claim">
              <h4><span style="color:{colour}">{verdict.status.value}</span>
                  <span class="tag">{verdict.severity.value}</span>
                  <span class="tag">confidence {verdict.confidence:.2f}</span>
                  <span class="tag">{_esc(verdict.category.value)}</span></h4>
              <p><b>Claim:</b> {_esc(verdict.claim_text)}</p>
              <p class="small">{_esc(verdict.claim_locator)}</p>
              <p>{_esc(verdict.explanation)}</p>
              {evidence}{missing}{correction}
            </article>"""

        verdicts = [
            v
            for v in sorted(report.verdicts, key=lambda v: (-v.severity.rank, v.status.value))
            if include_passing_claims or v.status is not VerificationStatus.VERIFIED
        ]

        rows = "".join(
            f"<tr><th>{_esc(str(k))}</th><td>{_esc(str(v))}</td></tr>"
            for k, v in summary_rows(bundle)
        )
        findings = "".join(
            f"<article class='finding'><h4>{_esc(f.title)} "
            f"<span class='tag'>{f.severity.value}</span></h4>"
            f"<p>{_esc(f.description)}</p>"
            f"<p class='fix'><b>Recommendation:</b> {_esc(f.recommendation)}</p></article>"
            for f in report.findings
        )
        plan = "".join(
            f"<li><b>{'BLOCKING — ' if i.blocking else ''}{_esc(i.title)}</b>"
            f"<div class='small'>{_esc(i.reason)}</div>"
            f"<div class='fix'>{_esc(i.action)}</div></li>"
            for i in bundle.plan.items
        )

        return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>ATE Verification Report — {_esc(report.document.title or 'Untitled')}</title>
<style>
  @page {{ size: letter; margin: 18mm; }}
  body {{ font: 12px/1.5 -apple-system, Segoe UI, Roboto, Helvetica, Arial, sans-serif;
         color: #111827; max-width: 900px; margin: 0 auto; padding: 24px; }}
  h1 {{ font-size: 22px; margin: 0; }} h2 {{ font-size: 15px; margin-top: 28px;
      border-bottom: 1px solid #e5e7eb; padding-bottom: 4px; }}
  h4 {{ font-size: 12px; margin: 0 0 6px; }}
  .sub {{ color: #6b7280; }}
  .score {{ border: 2px solid #111827; padding: 14px; margin: 16px 0; display: flex;
           gap: 20px; align-items: center; }}
  .score .n {{ font-size: 34px; font-weight: 700; }}
  table {{ border-collapse: collapse; width: 100%; }}
  th, td {{ border: 1px solid #e5e7eb; padding: 6px 8px; text-align: left;
           vertical-align: top; font-size: 11px; }}
  th {{ background: #f9fafb; width: 30%; }}
  .claim, .finding {{ border-left: 3px solid #d1d5db; padding: 8px 12px; margin: 10px 0;
                     page-break-inside: avoid; }}
  .tag {{ background: #f3f4f6; border-radius: 3px; padding: 1px 6px; font-size: 10px;
         font-weight: 500; color: #374151; margin-left: 6px; }}
  .ev {{ background: #f9fafb; border-left: 2px solid #9ca3af; padding: 6px 8px;
        margin: 6px 0; font-size: 11px; }}
  .fix {{ background: #ecfdf5; border-left: 2px solid #059669; padding: 6px 8px;
         font-size: 11px; }}
  .small {{ color: #6b7280; font-size: 11px; }}
  .note {{ background: #fffbeb; border: 1px solid #fcd34d; padding: 10px; font-size: 11px; }}
</style></head><body>
<div class="note"><b>Rendered as print-ready HTML.</b> ReportLab is not installed, so the
PDF exporter produced this file instead. It contains the complete report — print to PDF
from your browser, or install ReportLab (<code>pip install reportlab</code>) for native
PDF output.</div>
<h1>Automotive Truth Engine</h1>
<p class="sub">Pre-publication verification report</p>
<h2>{_esc(report.document.title or 'Untitled document')}</h2>
<p class="sub">{_esc(report.scope.dealer_name)} · {_esc(report.scope.brand)} ·
   {_esc(report.document.content_type.value)}</p>
<div class="score"><div><div class="n">{summary.truth_score:.1f}</div>
  <div class="small">Truth Score / 100</div></div>
  <div><b>{_esc(summary.publication_recommendation)}</b></div></div>
<h2>Executive summary</h2><table>{rows}</table>
<h2>Remediation plan</h2><p>{_esc(bundle.plan.summary)}</p><ol>{plan}</ol>
<h2>Claim-by-claim verification</h2>{''.join(verdict_html(v) for v in verdicts)}
<h2>Document-level findings</h2>{findings or '<p class="small">None.</p>'}
<p class="small">Report {report.id} · run {report.run_id} · engine
   {report.engine_version} · generated {report.generated_at.isoformat()}</p>
</body></html>"""


def _esc(value: Any) -> str:
    return html.escape(str(value or ""), quote=False)
