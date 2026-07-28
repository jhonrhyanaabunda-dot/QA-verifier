"""FastAPI application.

Wiring only: logging, error translation, CORS, and router mounting. Every domain
decision lives in a module; this file should stay boring.

Errors are translated centrally so the API emits one envelope shape
(`{"error": {"code", "message", "details"}}`) regardless of which layer raised. Routes
never build error responses by hand.
"""

from __future__ import annotations

import logging
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.v1.router import api_router
from app.core.config import get_settings
from app.core.di import get_container
from app.core.errors import ATEError, ValidationError
from app.web.console import router as console_router

logger = logging.getLogger(__name__)

DESCRIPTION = """
The final quality gate for automotive content before publication.

Every factual statement in a document is extracted, classified, and checked against
trusted sources — the client knowledge base, OEM specifications, OEM press material,
internal QA rules, and the internal style guide.

**Core guarantee:** a claim is never reported as `VERIFIED` unless the engine holds at
least one retrieved evidence record from a trusted source that supports it. When a
claim cannot be proven, the response says so, names the evidence that is missing, and
recommends replacement text.
"""


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)

    # Refuse to construct a misconfigured application. Under strict dependencies this
    # raises before a single route is mounted, so the process cannot serve traffic it
    # is unable to verify content with.
    settings.validate_runtime()

    app = FastAPI(
        title="Automotive Truth Engine",
        description=DESCRIPTION,
        version=settings.engine_version,
        docs_url="/docs",
        openapi_url="/openapi.json",
    )

    # The dashboard is deployed separately, so its origin is named explicitly.
    # `allow_credentials` with a wildcard origin is rejected by every browser, so a
    # production deployment that forgot ATE_CORS_ORIGINS gets no cross-origin access
    # rather than a silently permissive one.
    allowed_origins = list(settings.cors_origins) or (
        [] if settings.is_production else ["http://localhost:3000", "http://127.0.0.1:3000"]
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Request-Id"],
        max_age=600,
    )

    # -- observability -------------------------------------------------

    @app.middleware("http")
    async def request_context(request: Request, call_next):  # noqa: ANN001, ANN202
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
        started = time.monotonic()
        response = await call_next(request)
        elapsed_ms = (time.monotonic() - started) * 1000
        response.headers["x-request-id"] = request_id
        response.headers["x-response-time-ms"] = f"{elapsed_ms:.1f}"
        logger.info(
            "%s %s -> %s in %.1fms [%s]",
            request.method,
            request.url.path,
            response.status_code,
            elapsed_ms,
            request_id,
        )
        return response

    # -- error translation ---------------------------------------------

    @app.exception_handler(ATEError)
    async def handle_ate_error(request: Request, exc: ATEError):  # noqa: ANN001, ANN202
        if exc.http_status >= 500:
            logger.exception("Unhandled application error on %s", request.url.path)
        else:
            logger.info("%s on %s: %s", exc.code, request.url.path, exc.message)
        return JSONResponse(status_code=exc.http_status, content=exc.to_envelope())

    @app.exception_handler(RequestValidationError)
    async def handle_validation(request: Request, exc: RequestValidationError):  # noqa: ANN001, ANN202
        error = ValidationError(
            "The request body or query parameters are invalid.",
            details={"errors": exc.errors()},
        )
        return JSONResponse(status_code=error.http_status, content=error.to_envelope())

    @app.exception_handler(Exception)
    async def handle_unexpected(request: Request, exc: Exception):  # noqa: ANN001, ANN202
        logger.exception("Unexpected error on %s", request.url.path)
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "internal_error",
                    "message": "An unexpected error occurred. The incident has been logged.",
                    "details": {},
                }
            },
        )

    # -- routes ---------------------------------------------------------

    app.include_router(api_router, prefix=settings.api_prefix)

    # Server-rendered console at the root. Ships with the API so the platform is
    # usable in a browser without a Node toolchain; the Next.js app in frontend/
    # remains the production dashboard and talks to the same /api/v1 surface.
    app.include_router(console_router)

    @app.get("/health", tags=["meta"], summary="Liveness probe")
    def health() -> dict:
        return {"status": "ok", "version": settings.engine_version}

    @app.get("/ready", tags=["meta"], summary="Readiness probe")
    def ready() -> dict:
        """Ready means the knowledge base loaded and retrieval is indexed.

        An empty index would make every claim look unsupported, so a container in that
        state must not receive traffic.
        """
        container = get_container()
        stats = container.knowledge_base.stats()
        fatal = len(container.knowledge_base.fatal_issues)
        indexed = container.retrieval.is_indexed
        healthy = indexed and stats["records"] > 0 and fatal == 0
        return {
            "status": "ready" if healthy else "not-ready",
            "knowledge_records": stats["records"],
            "fatal_knowledge_issues": fatal,
            "retrieval_indexed": indexed,
        }

    @app.on_event("startup")
    def warm_up() -> None:
        """Load and index the knowledge base before the first request.

        Doing this lazily would make the first user of every deployment absorb a
        multi-second index build.
        """
        container = get_container()
        stats = container.knowledge_base.stats()
        container.retrieval.index()
        logger.info(
            "Automotive Truth Engine %s ready — %s dealership(s), %s record(s), LLM=%s",
            settings.engine_version,
            stats["clients"],
            stats["records"],
            container.llm.name if container.llm.available else "disabled",
        )
        if settings.open_console:
            # Not a defect and not a blocker — the console is meant to open directly.
            # It is logged because on a publicly reachable host it means client content
            # is publicly reachable too, and that should be a decision someone made
            # rather than a default nobody noticed.
            logger.log(
                logging.WARNING if settings.is_production else logging.INFO,
                "Review console is open: no sign-in step, all requests act as a single "
                "full-access identity. The JSON API still requires a bearer token. "
                "Set ATE_OPEN_CONSOLE=false to require sign-in.",
            )

        for issue in container.knowledge_base.fatal_issues:
            logger.error("Knowledge base fatal issue: %s", issue)

    return app


app = create_app()
