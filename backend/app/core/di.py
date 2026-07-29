"""Dependency container.

Single composition root. Every module declares its collaborators as constructor
arguments and never reaches for a global; this file is the only place that decides
which concrete implementation each abstraction gets. That is what makes the modules
independently testable — a test constructs the same objects with a `FrozenClock`, a
stub provider, and a fixture knowledge base, and nothing inside the modules notices.

Construction is lazy and memoized: importing the container is cheap, and the knowledge
base is read from disk exactly once per process.
"""

from __future__ import annotations

import logging
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:  # pragma: no cover - typing only
    from app.core.security import TokenService
    from app.db.store import RunStore
    from app.modules.audit.service import AuditService
    from app.modules.users.service import UserService

from app.core.clock import Clock, SystemClock
from app.core.config import Settings, get_settings
from app.modules.analysis.service import AnalysisService
from app.modules.evidence.service import EvidenceService
from app.modules.extraction.rules import RuleBasedExtractor
from app.modules.extraction.service import ExtractionService
from app.modules.ingestion.service import IngestionService
from app.modules.knowledge.loader import KnowledgeBase, KnowledgeLoader
from app.modules.knowledge.repository import KnowledgeRepository
from app.modules.llm.base import LLMProvider, NullProvider
from app.modules.llm.claude import ClaudeProvider
from app.modules.llm.openai import OpenAIProvider
from app.modules.recommendation.service import RecommendationService
from app.modules.reporting.service import ReportingService
from app.modules.retrieval.embeddings import EmbeddingProvider, build_embedder
from app.modules.retrieval.service import RetrievalService
from app.modules.retrieval.vector_store import InMemoryVectorStore, VectorStore
from app.modules.verification.adjudicator import (
    DeterministicAdjudicator,
    LLMAdjudicator,
)
from app.modules.verification.engine import VerificationEngine
from app.modules.verification.policy import VerificationPolicy
from app.pipeline import VerificationPipeline

logger = logging.getLogger(__name__)


class Container:
    """Wires the application together."""

    def __init__(
        self,
        settings: Optional[Settings] = None,
        *,
        clock: Optional[Clock] = None,
        knowledge_root: Optional[Path] = None,
        llm_provider: Optional[LLMProvider] = None,
        vector_store: Optional[VectorStore] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.clock: Clock = clock or SystemClock()
        self._knowledge_root = knowledge_root or self.settings.knowledge_root
        self._llm_override = llm_provider
        self._vector_store_override = vector_store

    # -- knowledge ---------------------------------------------------------

    @cached_property
    def knowledge_base(self) -> KnowledgeBase:
        # Non-strict: a single malformed client file must not take the whole platform
        # down. Fatal issues are surfaced through /admin/knowledge and the validator CLI.
        kb = KnowledgeLoader(self._knowledge_root).load(strict=False)
        for issue in kb.issues:
            (logger.error if issue.fatal else logger.warning)("Knowledge base: %s", issue)
        return kb

    @cached_property
    def repository(self) -> KnowledgeRepository:
        return KnowledgeRepository(self.knowledge_base)

    # -- LLM ---------------------------------------------------------------

    @cached_property
    def llm(self) -> LLMProvider:
        if self._llm_override is not None:
            return self._llm_override
        if not self.settings.claude_enabled:
            # Reaching here always means the absence was declared: `validate_runtime`
            # refuses to start otherwise. Naming which switch allowed it matters —
            # reading "intentional" while looking at the wrong variable is how an
            # accidental posture survives a review.
            waived_by = (
                "ATE_REQUIRE_ADJUDICATOR=false"
                if self.settings.strict_dependencies
                else "ATE_STRICT_DEPENDENCIES=false"
            )
            logger.info(
                "No adjudicator configured; running the deterministic engine only "
                "(%s, so this is intentional). Claims needing linguistic judgement "
                "will resolve to NEEDS_HUMAN_REVIEW and every report will say so.",
                waived_by,
            )
            return NullProvider()
        return ClaudeProvider(
            api_key=self.settings.anthropic_api_key,
            model=self.settings.claude_model,
            effort=self.settings.claude_effort,
            max_tokens=self.settings.claude_max_tokens,
            timeout_seconds=self.settings.claude_timeout_seconds,
        )

    @cached_property
    def secondary_llm(self) -> Optional[LLMProvider]:
        if not self.settings.secondary_enabled:
            return None
        return OpenAIProvider(
            api_key=self.settings.openai_api_key, model=self.settings.openai_model
        )

    # -- retrieval ---------------------------------------------------------

    @cached_property
    def embedder(self) -> EmbeddingProvider:
        return build_embedder(self.settings.embedding_backend, self.settings.embedding_dim)

    @cached_property
    def vector_store(self) -> VectorStore:
        return self._vector_store_override or InMemoryVectorStore()

    @cached_property
    def retrieval(self) -> RetrievalService:
        service = RetrievalService(
            repository=self.repository,
            embedder=self.embedder,
            vector_store=self.vector_store,
            vector_weight=self.settings.hybrid_vector_weight,
            top_k=self.settings.retrieval_top_k,
            min_score=self.settings.retrieval_min_score,
        )
        service.index()
        return service

    # -- pipeline stages ---------------------------------------------------

    @cached_property
    def ingestion(self) -> IngestionService:
        return IngestionService()

    @cached_property
    def extraction(self) -> ExtractionService:
        return ExtractionService(
            llm=self.llm if self.llm.available else None,
            rule_extractor=RuleBasedExtractor(),
            repository=self.repository,
        )

    @cached_property
    def policy(self) -> VerificationPolicy:
        return VerificationPolicy(
            min_confidence=self.settings.verify_min_confidence,
            current_model_year=self.settings.current_model_year,
        )

    @cached_property
    def verification(self) -> VerificationEngine:
        adjudicators: list = [DeterministicAdjudicator()]
        if self.llm.available:
            adjudicators.append(LLMAdjudicator(self.llm, effort=self.settings.claude_effort))

        secondary = None
        if self.secondary_llm is not None and self.secondary_llm.available:
            secondary = LLMAdjudicator(self.secondary_llm)

        return VerificationEngine(
            retrieval=self.retrieval,
            policy=self.policy,
            adjudicators=adjudicators,
            secondary=secondary,
            clock=self.clock,
            max_workers=self.settings.max_verify_workers,
        )

    @cached_property
    def analysis(self) -> AnalysisService:
        return AnalysisService(
            repository=self.repository,
            current_model_year=self.settings.current_model_year,
        )

    @cached_property
    def evidence(self) -> EvidenceService:
        return EvidenceService(self.repository)

    @cached_property
    def recommendations(self) -> RecommendationService:
        return RecommendationService()

    @cached_property
    def reporting(self) -> ReportingService:
        return ReportingService(
            evidence_service=self.evidence,
            recommendation_service=self.recommendations,
            engine_version=self.settings.engine_version,
        )

    @cached_property
    def pipeline(self) -> VerificationPipeline:
        return VerificationPipeline(
            ingestion=self.ingestion,
            repository=self.repository,
            extraction=self.extraction,
            verification=self.verification,
            analysis=self.analysis,
            reporting=self.reporting,
            clock=self.clock,
        )

    # -- API-layer services ------------------------------------------------

    @cached_property
    def tokens(self) -> "TokenService":
        from app.core.security import TokenService

        return TokenService(
            secret=self.settings.jwt_secret,
            algorithm=self.settings.jwt_algorithm,
            access_ttl_minutes=self.settings.access_token_ttl_minutes,
            refresh_ttl_days=self.settings.refresh_token_ttl_days,
        )

    @cached_property
    def session_factory(self) -> Optional[Any]:
        """SQLAlchemy session factory.

        Under `strict_dependencies` a database is mandatory and an unreachable one is
        a hard failure — reports are the evidence that content was checked before
        publication, and silently keeping them in a process that is about to be
        recycled is worse than refusing to start.

        With strict mode explicitly disabled (local development, CI), `None` selects
        in-memory storage. That is a declared environment choice, not a runtime
        degradation the operator has to notice.
        """
        try:
            from sqlalchemy import text

            from app.db.session import get_session_factory

            factory = get_session_factory(self.settings)
            with factory() as session:
                session.execute(text("SELECT 1"))
            logger.info("Connected to the reports database.")
            return factory
        except Exception as exc:  # noqa: BLE001
            if self.settings.strict_dependencies:
                from app.core.errors import ConfigurationError

                raise ConfigurationError(
                    "The reports database is unreachable and durable storage is "
                    "required in this environment.",
                    details={
                        "cause": f"{exc.__class__.__name__}: {exc}",
                        "remedy": (
                            "Check ATE_DATABASE_URL, that the database accepts "
                            "connections from this network, and that migrations have "
                            "been applied (`alembic upgrade head`)."
                        ),
                    },
                ) from exc
            logger.info(
                "No database configured; using in-memory storage "
                "(ATE_STRICT_DEPENDENCIES is off, so this is intentional)."
            )
            return None

    @cached_property
    def store(self) -> "RunStore":
        from app.db.store import InMemoryStore, SqlStore

        factory = self.session_factory
        return SqlStore(factory) if factory is not None else InMemoryStore()

    @cached_property
    def audit(self) -> "AuditService":
        from app.modules.audit.service import AuditService

        return AuditService(session_factory=self.session_factory)

    @cached_property
    def users(self) -> "UserService":
        from app.modules.users.service import UserService

        return UserService(session_factory=self.session_factory)

    def begin_run(self, *, document, dealer_slug: str, principal) -> Any:  # noqa: ANN001
        """Register a queued run so the client has an id to poll immediately."""
        from app.domain.models import VerificationRun

        requested_by = getattr(principal, "user_id", None)
        # Persist the document before anything references it: runs and reports both
        # carry a foreign key to it.
        self.store.save_document(document, dealer_slug=dealer_slug, uploaded_by=requested_by)

        run = VerificationRun(
            document_id=document.id,
            dealer_slug=dealer_slug,
            content_type=document.content_type,
            requested_by=requested_by,
            started_at=self.clock.now(),
        )
        self.store.save_run(run)
        return run

    def reload_knowledge(self) -> dict[str, object]:
        """Re-read the knowledge tree and rebuild retrieval, in place.

        Lets an operator correct a specification pack and have the next verification
        use it without restarting the service.
        """
        for attribute in ("knowledge_base", "repository", "retrieval", "analysis", "evidence"):
            self.__dict__.pop(attribute, None)
        stats = self.knowledge_base.stats()
        self.retrieval.index()
        return {
            **stats,
            "issues": [str(i) for i in self.knowledge_base.issues],
        }

    # -- diagnostics -------------------------------------------------------

    def health(self) -> dict[str, object]:
        return {
            "environment": self.settings.env,
            "engine_version": self.settings.engine_version,
            "knowledge": self.knowledge_base.stats(),
            "knowledge_issues": [str(i) for i in self.knowledge_base.issues],
            "retrieval": self.retrieval.stats(),
            "llm": {
                "primary": self.llm.name,
                "primary_available": self.llm.available,
                "model": self.settings.claude_model if self.llm.available else None,
                "secondary_enabled": self.settings.secondary_enabled,
            },
        }


_container: Optional[Container] = None


def get_container() -> Container:
    """Process-wide container. Tests construct their own instead of using this."""
    global _container
    if _container is None:
        _container = Container()
    return _container


def reset_container() -> None:
    """Drop the cached container (used by tests and after a knowledge reindex)."""
    global _container
    _container = None
