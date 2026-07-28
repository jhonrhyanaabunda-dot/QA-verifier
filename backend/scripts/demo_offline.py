"""Offline end-to-end demonstration.

Runs the complete pipeline — ingestion, extraction, classification, retrieval,
verification, analysis, recommendation, reporting — with **no network access and no
API key**, against the fictional Aurora / Example Motors fixture world.

Every verdict printed here was produced by the deterministic path: structured numeric
comparison, closed-world entity checks, effective-date gates, and the declarative QA
rule engine. Configuring `ANTHROPIC_API_KEY` adds model adjudication on top of this
for the claims the deterministic path declines; it does not replace any of it.

    python3 -m scripts.demo_offline
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.clock import FrozenClock  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.core.di import Container  # noqa: E402
from app.domain.enums import ContentType, ExportFormat, SourceFormat, VerificationStatus  # noqa: E402

BACKEND = Path(__file__).resolve().parents[1]
FIXTURE_KNOWLEDGE = BACKEND / "tests" / "fixtures" / "knowledge"
FIXTURE_CONTENT = BACKEND / "tests" / "fixtures" / "content" / "vertex-review.md"

#: Frozen so the demo is reproducible and the expired-June-offer gate always fires.
REVIEW_DATE = datetime(2026, 7, 28, 12, 0, tzinfo=timezone.utc)

RESET, BOLD, DIM = "\033[0m", "\033[1m", "\033[2m"
COLORS = {
    "VERIFIED": "\033[32m",
    "FALSE": "\033[31m",
    "UNSUPPORTED": "\033[33m",
    "OUTDATED": "\033[35m",
    "AMBIGUOUS": "\033[36m",
    "NEEDS_HUMAN_REVIEW": "\033[34m",
    "CRITICAL": "\033[41m\033[97m",
    "HIGH": "\033[31m",
    "MEDIUM": "\033[33m",
    "LOW": "\033[90m",
}


def color(text: str, key: str) -> str:
    return f"{COLORS.get(key, '')}{text}{RESET}"


def rule(title: str = "") -> None:
    line = "─" * 78
    print(f"\n{DIM}{line}{RESET}")
    if title:
        print(f"{BOLD}{title}{RESET}\n")


def wrap(text: str, indent: str = "    ", width: int = 74) -> str:
    import textwrap

    return textwrap.fill(
        " ".join(text.split()), width=width, initial_indent=indent, subsequent_indent=indent
    )


def main() -> int:
    print(f"\n{BOLD}AUTOMOTIVE TRUTH ENGINE — offline pipeline demonstration{RESET}")
    print(f"{DIM}No network. No API key. Deterministic path only.{RESET}")

    settings = Settings(
        knowledge_root=FIXTURE_KNOWLEDGE,
        current_model_year=2026,
        verify_min_confidence=0.70,
        anthropic_api_key=None,
    )
    container = Container(settings=settings, clock=FrozenClock(REVIEW_DATE))

    rule("KNOWLEDGE BASE")
    stats = container.knowledge_base.stats()
    print(f"    root       {FIXTURE_KNOWLEDGE.relative_to(BACKEND)}")
    print(f"    dealers    {stats['clients']}   brands {stats['brands']}   "
          f"spec packs {stats['spec_packs']}")
    print(f"    records    {stats['records']} searchable facts indexed")
    for issue in container.knowledge_base.issues:
        print(f"    {DIM}{issue}{RESET}")

    rule("SCOPE")
    scope = container.repository.scope_for("example-motors")
    print(f"    dealership {scope.dealer_name}")
    print(f"    brand      {scope.brand}   (OEM data for any other brand is refused)")
    print(f"    review date {REVIEW_DATE.date().isoformat()}")

    rule("RUNNING PIPELINE")
    result = container.pipeline.run(
        raw=FIXTURE_CONTENT.read_text(encoding="utf-8"),
        dealer_slug="example-motors",
        content_type=ContentType.BLOG_ARTICLE,
        source_format=SourceFormat.MARKDOWN,
        filename=FIXTURE_CONTENT.name,
        requested_by="demo",
    )

    if not result.succeeded or result.bundle is None:
        print(f"    {color('FAILED', 'FALSE')}: {result.run.error}")
        return 1

    bundle = result.bundle
    report = bundle.report
    summary = report.summary

    for stage, seconds in result.stage_timings.items():
        print(f"    {stage:<14} {seconds:>6.3f}s")
    print(f"    {'total':<14} {result.duration_seconds:>6.3f}s")

    # ---------------------------------------------------------------- summary
    rule("EXECUTIVE SUMMARY")
    score_key = "VERIFIED" if summary.truth_score >= 95 else (
        "UNSUPPORTED" if summary.truth_score >= 80 else "FALSE"
    )
    print(f"    {BOLD}Truth Score  {color(f'{summary.truth_score:.1f} / 100', score_key)}{RESET}")
    print(wrap(summary.publication_recommendation))
    print()
    print(f"    total claims        {summary.total_claims}")
    for label, value, key in (
        ("verified", summary.verified_claims, "VERIFIED"),
        ("false", summary.false_claims, "FALSE"),
        ("unsupported", summary.unsupported_claims, "UNSUPPORTED"),
        ("ambiguous", summary.ambiguous_claims, "AMBIGUOUS"),
        ("outdated", summary.outdated_claims, "OUTDATED"),
        ("needs human review", summary.needs_human_review_claims, "NEEDS_HUMAN_REVIEW"),
    ):
        print(f"    {label:<19} {color(str(value), key)}")
    print(f"    contradictions      {summary.contradictions}")
    print(f"    hallucinations      {summary.hallucinations}")
    print(f"    critical errors     {color(str(summary.critical_errors), 'CRITICAL')}")
    print(f"    warnings            {summary.warnings}")
    print(f"    decisive coverage   {summary.coverage_ratio * 100:.0f}%")

    # ---------------------------------------------------------------- verdicts
    rule("CLAIM VERDICTS (blocking first)")
    ordered = sorted(
        report.verdicts,
        key=lambda v: (v.status is VerificationStatus.VERIFIED, -v.severity.rank),
    )
    for verdict in ordered:
        print(
            f"  {color(verdict.status.value.ljust(19), verdict.status.value)} "
            f"{color(verdict.severity.value.ljust(8), verdict.severity.value)} "
            f"conf {verdict.confidence:.2f}  {DIM}{verdict.category.value}{RESET}"
        )
        print(wrap(f'"{verdict.claim_text}"', indent="      "))
        print(wrap(verdict.explanation, indent="      → "))
        for evidence in verdict.evidence[:1]:
            print(f"{DIM}{wrap(f'evidence: {evidence.title} — {evidence.locator}', '        ')}{RESET}")
        if verdict.missing_evidence:
            print(f"{DIM}{wrap('missing: ' + verdict.missing_evidence[0], '        ')}{RESET}")
        if verdict.recommended_correction:
            print(wrap(f"FIX: {verdict.recommended_correction}", indent="      "))
        print()

    # ---------------------------------------------------------------- findings
    rule("DOCUMENT-LEVEL FINDINGS")
    if not report.findings:
        print("    None.")
    for finding in report.findings:
        print(
            f"  {color(finding.severity.value.ljust(8), finding.severity.value)} "
            f"{DIM}{finding.type.value}{RESET}  {BOLD}{finding.title}{RESET}"
        )
        print(wrap(finding.description, indent="      "))
        print(wrap(f"FIX: {finding.recommendation}", indent="      "))
        print()

    # ------------------------------------------------------------------- plan
    rule("REMEDIATION PLAN")
    print(wrap(bundle.plan.summary, indent="    "))
    print()
    for item in bundle.plan.items[:12]:
        gate = color(" BLOCKING ", "CRITICAL") if item.blocking else f"{DIM} advisory {RESET}"
        print(f"  {item.order:>2}. {gate} {color(item.severity.value, item.severity.value)}  "
              f"{BOLD}{item.title}{RESET}")
        print(wrap(item.action, indent="      "))
    if len(bundle.plan.items) > 12:
        print(f"\n    {DIM}… and {len(bundle.plan.items) - 12} more item(s){RESET}")

    # ---------------------------------------------------------------- exports
    rule("EXPORTS")
    output = BACKEND / ".artifacts"
    output.mkdir(exist_ok=True)
    for fmt in (ExportFormat.JSON, ExportFormat.CSV, ExportFormat.PDF):
        try:
            export = container.reporting.export(bundle, fmt)
            (output / export.filename).write_bytes(export.content)
            print(f"    {str(fmt):<5} {len(export):>8,} bytes → .artifacts/{export.filename}")
        except Exception as exc:  # noqa: BLE001
            print(f"    {str(fmt):<5} {DIM}unavailable: {exc}{RESET}")

    if bundle.degradations:
        rule("COVERAGE CAVEATS")
        for note in bundle.degradations:
            print(wrap(f"• {note}", indent="    "))

    rule()
    print(f"{DIM}Report {report.id} · run {report.run_id} · engine {report.engine_version}{RESET}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
