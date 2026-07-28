"""Background worker.

Consumes queued verification jobs from Redis. In-process background tasks (what the
API uses by default) are fine for a handful of documents; a worker exists because a
bulk site audit is hundreds of documents and should not compete with request handling
for the API's event loop.

    python -m app.workers.runner

Falls back to a polling loop over the run store when Redis is unavailable, so a
single-node deployment still drains its queue.
"""

from __future__ import annotations

import json
import logging
import signal
import time
from typing import Any, Optional

from app.core.config import get_settings
from app.core.di import get_container
from app.domain.enums import RunStatus

logger = logging.getLogger(__name__)

QUEUE_KEY = "ate:verification:queue"
POLL_INTERVAL_SECONDS = 2.0


class Worker:
    """Drains the verification queue."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self.container = get_container()
        self._running = True
        self._redis: Optional[Any] = None

    # -- lifecycle -----------------------------------------------------

    def stop(self, *_: Any) -> None:
        logger.info("Shutdown requested; finishing the current job then exiting.")
        self._running = False

    def run(self) -> None:
        signal.signal(signal.SIGTERM, self.stop)
        signal.signal(signal.SIGINT, self.stop)

        logger.info(
            "Worker started — knowledge records: %s, LLM: %s",
            self.container.knowledge_base.stats()["records"],
            self.container.llm.name if self.container.llm.available else "disabled",
        )

        redis = self._connect()
        while self._running:
            job = self._next_job(redis)
            if job is None:
                time.sleep(POLL_INTERVAL_SECONDS)
                continue
            self._process(job)

        logger.info("Worker stopped.")

    # -- queue ---------------------------------------------------------

    def _connect(self) -> Optional[Any]:
        try:
            import redis

            client = redis.Redis.from_url(self.settings.redis_url)
            client.ping()
            logger.info("Connected to Redis at %s", self.settings.redis_url)
            return client
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Redis unavailable (%s); falling back to polling the run store.",
                exc.__class__.__name__,
            )
            return None

    def _next_job(self, redis: Optional[Any]) -> Optional[dict]:
        if redis is not None:
            raw = redis.blpop(QUEUE_KEY, timeout=int(POLL_INTERVAL_SECONDS))
            if not raw:
                return None
            try:
                return json.loads(raw[1])
            except (ValueError, IndexError):
                logger.error("Discarding an unparseable queue entry.")
                return None

        queued = [
            r
            for r in self.container.store.list_runs(limit=20)
            if r.status is RunStatus.QUEUED
        ]
        if not queued:
            return None
        run = queued[0]
        return {"run_id": run.id, "document_id": run.document_id, "dealer_slug": run.dealer_slug}

    # -- processing ----------------------------------------------------

    def _process(self, job: dict) -> None:
        run_id = job.get("run_id", "")
        logger.info("Processing run %s", run_id)

        run = self.container.store.get_run(run_id)
        if run is None:
            logger.error("Run %s is queued but not in the store; skipping.", run_id)
            return

        document = self._load_document(run.document_id)
        if document is None:
            run.status = RunStatus.FAILED
            run.error = (
                f"Document {run.document_id} could not be loaded, so the run cannot proceed."
            )
            self.container.store.save_run(run)
            return

        result = self.container.pipeline.run_document(
            document=document,
            dealer_slug=run.dealer_slug,
            requested_by=run.requested_by,
            on_progress=self.container.store.save_run,
            run=run,
        )
        self.container.store.save_run(result.run)

        if result.succeeded and result.bundle is not None:
            stored = self.container.store.save_report(result.bundle)
            result.run.report_id = stored.id
            self.container.store.save_run(result.run)
            logger.info(
                "Run %s finished — Truth Score %.1f, %d blocker(s)",
                run_id,
                stored.truth_score,
                result.bundle.plan.blocking_count,
            )
        else:
            logger.error("Run %s failed: %s", run_id, result.run.error)

    def _load_document(self, document_id: str):  # noqa: ANN202
        """Rehydrate a stored document.

        Requires the database — a worker with no persistence has no way to reach the
        content a queued job refers to, and must say so rather than silently succeed.
        """
        factory = self.container.session_factory
        if factory is None:
            logger.error(
                "No database configured; the worker cannot load queued documents. "
                "Run verification through the API instead, or configure ATE_DATABASE_URL."
            )
            return None

        from app.db.models import Document
        from app.domain.models import ContentBlock, NormalizedDocument

        session = factory()
        try:
            row = session.get(Document, document_id)
            if row is None:
                return None
            return NormalizedDocument(
                id=row.id,
                title=row.title,
                source_format=row.source_format,
                content_type=row.content_type,
                source_uri=row.source_uri,
                blocks=[ContentBlock(**b) for b in (row.blocks or [])],
                raw_text=row.raw_text,
                checksum=row.checksum,
                word_count=row.word_count,
            )
        finally:
            session.close()


def main() -> int:
    from app.main import configure_logging

    configure_logging(get_settings().log_level)
    Worker().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
