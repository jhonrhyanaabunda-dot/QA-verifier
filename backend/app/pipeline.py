"""The verification pipeline.

One class that walks a document through every module in order and produces a report.
It owns sequencing and progress reporting only — all judgement lives in the modules it
calls, so the pipeline reads as the specification of the process:

    ingest → identify dealership → extract → classify → verify → analyze → recommend → report

**Dealership identification happens before any verification work.** The `TenantScope`
is constructed first and threaded through every subsequent call; nothing in the
pipeline can retrieve, adjudicate, or report without it.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Callable, Optional

from app.core.clock import Clock, SystemClock
from app.domain.enums import ContentType, RunStatus, SourceFormat
from app.domain.models import NormalizedDocument, TenantScope, VerificationRun
from app.modules.analysis.service import AnalysisService
from app.modules.extraction.service import ExtractionService
from app.modules.ingestion.base import RawInput
from app.modules.ingestion.service import IngestionService
from app.modules.knowledge.repository import KnowledgeRepository
from app.modules.reporting.service import ReportBundle, ReportingService
from app.modules.verification.engine import VerificationEngine

logger = logging.getLogger(__name__)

#: Fractional progress at the end of each stage, for the dashboard progress bar.
_STAGE_PROGRESS = {
    RunStatus.INGESTING: 0.10,
    RunStatus.EXTRACTING: 0.25,
    RunStatus.VERIFYING: 0.80,
    RunStatus.ANALYZING: 0.92,
    RunStatus.REPORTING: 1.00,
}

ProgressHook = Callable[[VerificationRun], None]


@dataclass
class PipelineResult:
    run: VerificationRun
    bundle: Optional[ReportBundle] = None
    duration_seconds: float = 0.0
    stage_timings: dict[str, float] = field(default_factory=dict)

    @property
    def succeeded(self) -> bool:
        return self.run.status is RunStatus.COMPLETED and self.bundle is not None


class VerificationPipeline:
    """Coordinates the full content → report flow."""

    def __init__(
        self,
        *,
        ingestion: IngestionService,
        repository: KnowledgeRepository,
        extraction: ExtractionService,
        verification: VerificationEngine,
        analysis: AnalysisService,
        reporting: ReportingService,
        clock: Optional[Clock] = None,
    ) -> None:
        self._ingestion = ingestion
        self._repository = repository
        self._extraction = extraction
        self._verification = verification
        self._analysis = analysis
        self._reporting = reporting
        self._clock = clock or SystemClock()

    # -- entry points ------------------------------------------------------

    def run(
        self,
        *,
        raw: RawInput,
        dealer_slug: str,
        content_type: ContentType = ContentType.OTHER,
        source_format: Optional[SourceFormat] = None,
        filename: Optional[str] = None,
        title: Optional[str] = None,
        requested_by: Optional[str] = None,
        as_of: Optional[date] = None,
        on_progress: Optional[ProgressHook] = None,
    ) -> PipelineResult:
        """Verify a document supplied as text or bytes."""
        document = self._ingestion.ingest(
            raw,
            source_format=source_format,
            filename=filename,
            content_type=content_type,
            title=title,
        )
        return self.run_document(
            document=document,
            dealer_slug=dealer_slug,
            requested_by=requested_by,
            as_of=as_of,
            on_progress=on_progress,
        )

    def run_url(
        self,
        *,
        url: str,
        dealer_slug: str,
        content_type: ContentType = ContentType.OTHER,
        render_javascript: bool = False,
        requested_by: Optional[str] = None,
        as_of: Optional[date] = None,
        on_progress: Optional[ProgressHook] = None,
    ) -> PipelineResult:
        document = self._ingestion.ingest_url(
            url, content_type=content_type, render_javascript=render_javascript
        )
        return self.run_document(
            document=document,
            dealer_slug=dealer_slug,
            requested_by=requested_by,
            as_of=as_of,
            on_progress=on_progress,
        )

    # -- core --------------------------------------------------------------

    def run_document(
        self,
        *,
        document: NormalizedDocument,
        dealer_slug: str,
        requested_by: Optional[str] = None,
        as_of: Optional[date] = None,
        on_progress: Optional[ProgressHook] = None,
        run: Optional[VerificationRun] = None,
    ) -> PipelineResult:
        """Verify an already-normalized document.

        `run` lets a caller supply a run record it has already registered and handed
        back to a client — the API does this so the id the client polls is the id the
        pipeline updates, rather than a second one created here.
        """
        started = time.monotonic()
        when = as_of or self._clock.today()
        timings: dict[str, float] = {}

        run = run or VerificationRun(
            document_id=document.id,
            dealer_slug=dealer_slug,
            content_type=document.content_type,
            requested_by=requested_by,
            started_at=self._clock.now(),
        )
        run.status = RunStatus.INGESTING

        def advance(status: RunStatus, detail: str) -> None:
            run.status = status
            run.progress = _STAGE_PROGRESS.get(status, run.progress)
            run.stage_detail = detail
            if on_progress is not None:
                on_progress(run)

        try:
            # --- Step 0: identify the dealership --------------------------
            # Deliberately first. Without a scope there is no legal way to retrieve
            # anything, so an unknown dealer fails the run rather than producing a
            # report against no client context.
            scope: TenantScope = self._repository.scope_for(dealer_slug)
            advance(RunStatus.INGESTING, f"Ingested '{document.title}' for {scope.dealer_name}")

            degradations: list[str] = []

            # --- Step 1-3: extract and classify ---------------------------
            stage = time.monotonic()
            advance(RunStatus.EXTRACTING, "Extracting factual statements")
            extraction = self._extraction.extract(document, scope)
            degradations.extend(extraction.degradations)
            timings["extraction"] = round(time.monotonic() - stage, 3)
            advance(
                RunStatus.EXTRACTING,
                f"Extracted {len(extraction.claims)} claim(s)",
            )

            # --- Step 4: verify -------------------------------------------
            stage = time.monotonic()
            total = len(extraction.claims)

            def claim_progress(index: int, count: int, _verdict) -> None:  # noqa: ANN001
                run.progress = 0.25 + 0.55 * (index / max(count, 1))
                run.stage_detail = f"Verified {index} of {count} claim(s)"
                if on_progress is not None:
                    on_progress(run)

            advance(RunStatus.VERIFYING, f"Verifying {total} claim(s) against trusted sources")
            outcome = self._verification.verify_all(
                extraction.claims, scope, as_of=when, on_progress=claim_progress
            )
            degradations.extend(outcome.degradations)
            timings["verification"] = round(time.monotonic() - stage, 3)

            # --- Steps 5-6: cross-claim analysis --------------------------
            stage = time.monotonic()
            advance(RunStatus.ANALYZING, "Checking contradictions, fabrications and compliance")
            analysis = self._analysis.analyze(
                document=document,
                claims=extraction.claims,
                verdicts=outcome.verdicts,
                scope=scope,
                as_of=when,
            )
            degradations.extend(analysis.degradations)
            timings["analysis"] = round(time.monotonic() - stage, 3)

            # --- Steps 7-8: recommend and report --------------------------
            stage = time.monotonic()
            advance(RunStatus.REPORTING, "Building the report")
            bundle = self._reporting.build(
                run_id=run.id,
                document=document,
                scope=scope,
                verdicts=outcome.verdicts,
                findings=analysis.findings,
                as_of=when,
                degradations=degradations,
            )
            timings["reporting"] = round(time.monotonic() - stage, 3)

            run.status = RunStatus.COMPLETED
            run.progress = 1.0
            run.stage_detail = (
                f"Truth Score {bundle.report.summary.truth_score:.1f} · "
                f"{bundle.plan.blocking_count} blocker(s)"
            )
            run.report_id = bundle.report.id
            run.finished_at = self._clock.now()
            if on_progress is not None:
                on_progress(run)

            duration = round(time.monotonic() - started, 3)
            logger.info(
                "Run %s completed in %.2fs — score %.1f, %d claims, %d findings",
                run.id,
                duration,
                bundle.report.summary.truth_score,
                len(outcome.verdicts),
                len(analysis.findings),
            )
            return PipelineResult(
                run=run, bundle=bundle, duration_seconds=duration, stage_timings=timings
            )

        except Exception as exc:  # noqa: BLE001
            logger.exception("Run %s failed", run.id)
            run.status = RunStatus.FAILED
            run.error = f"{exc.__class__.__name__}: {exc}"
            run.finished_at = self._clock.now()
            if on_progress is not None:
                on_progress(run)
            return PipelineResult(
                run=run,
                bundle=None,
                duration_seconds=round(time.monotonic() - started, 3),
                stage_timings=timings,
            )
