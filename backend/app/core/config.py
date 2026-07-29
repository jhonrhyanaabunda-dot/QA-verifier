"""Configuration.

Settings are read once from the environment into an immutable object. Deliberately
built on plain `pydantic.BaseModel` + `os.environ` rather than `pydantic-settings`, so
the deterministic core (domain, knowledge base, extraction, analysis) can be imported
and exercised with nothing but `pydantic` and `pyyaml` installed.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import ClassVar, Optional

from pydantic import BaseModel, ConfigDict, Field

_REPO_ROOT = Path(__file__).resolve().parents[3]


def _env(key: str, default: Optional[str] = None) -> Optional[str]:
    value = os.environ.get(key)
    return value if value not in (None, "") else default


def _env_bool(key: str, default: bool) -> bool:
    raw = _env(key)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(key: str, default: int) -> int:
    raw = _env(key)
    try:
        return int(raw) if raw is not None else default
    except ValueError:
        return default


def _env_list(key: str) -> tuple[str, ...]:
    """Comma-separated list, e.g. ATE_CORS_ORIGINS=https://a.com,https://b.com"""
    raw = _env(key)
    return tuple(part.strip() for part in raw.split(",") if part.strip()) if raw else ()


def _env_float(key: str, default: float) -> float:
    raw = _env(key)
    try:
        return float(raw) if raw is not None else default
    except ValueError:
        return default


class Settings(BaseModel):
    """Immutable application configuration."""

    model_config = ConfigDict(frozen=True)

    # --- Application ---
    env: str = "development"
    log_level: str = "INFO"
    api_prefix: str = "/api/v1"
    engine_version: str = "1.0.0"

    # --- Security ---
    jwt_secret: str = "insecure-development-secret-change-me"
    jwt_algorithm: str = "HS256"
    access_token_ttl_minutes: int = 30
    refresh_token_ttl_days: int = 14

    #: Serve the review console with no sign-in step — open the URL and you are in.
    #:
    #: This is access control, not authentication: the console runs as a single
    #: full-access identity (`console_principal()`), so permissions, tenant scoping, and
    #: the audit log all still apply, but everyone who can reach the URL is that one
    #: identity. Right for a laptop, a demo, or a network-restricted internal host.
    #: Wrong for a public URL, where it makes client content public — set
    #: `ATE_OPEN_CONSOLE=false` there to restore the sign-in screen.
    #:
    #: The JSON API is unaffected and always requires a bearer token; this governs the
    #: browser console only.
    open_console: bool = True

    # --- Infrastructure ---
    database_url: str = "postgresql+psycopg://ate:ate@localhost:5432/ate"
    db_pool_size: int = 10
    db_max_overflow: int = 20
    redis_url: str = "redis://localhost:6379/0"

    # --- Knowledge base ---
    knowledge_root: Path = _REPO_ROOT / "knowledge"

    # --- LLM ---
    anthropic_api_key: Optional[str] = None
    claude_model: str = "claude-opus-5"
    claude_effort: str = "high"
    claude_max_tokens: int = 16000
    claude_timeout_seconds: int = 180

    openai_api_key: Optional[str] = None
    openai_model: str = "gpt-4o"
    secondary_validation_enabled: bool = False

    # --- Embeddings / retrieval ---
    embedding_backend: str = "local"
    embedding_dim: int = 768
    retrieval_top_k: int = 8
    retrieval_min_score: float = 0.25
    hybrid_vector_weight: float = 0.6

    # --- Verification policy ---
    max_verify_workers: int = 8
    verify_min_confidence: float = Field(default=0.70, ge=0.0, le=1.0)
    offer_stale_after_days: int = 45
    current_model_year: int = 2026

    # --- CORS ---
    #: Exact origins allowed to call the API from a browser. The web dashboard is a
    #: separate deployment, so its origin must be named explicitly — a wildcard would
    #: not work anyway, because the dashboard sends credentials.
    cors_origins: tuple[str, ...] = ()

    # --- Storage ---
    s3_endpoint_url: Optional[str] = None
    s3_bucket: str = "ate-documents"
    s3_region: str = "us-east-1"

    # --- Runtime posture --------------------------------------------------
    #: When true, missing infrastructure is a startup error rather than a
    #: degraded runtime state. Set automatically for production and preview.
    strict_dependencies: bool = True

    #: Whether an LLM adjudicator is mandatory. Turning this off runs the deterministic
    #: engine alone: exact specification comparison, closed-world entity checks, offer
    #: dating, contradiction and superlative detection, OEM terminology and QA rules all
    #: still run. What is lost is linguistic judgement — implicit or compound claims are
    #: under-split, and anything needing interpretation resolves to NEEDS_HUMAN_REVIEW
    #: rather than being decided. Every report states this in its coverage caveats, so
    #: the reduction is visible to whoever approves the content rather than inferred.
    #:
    #: Deliberately separate from `strict_dependencies`: no adjudicator means fewer
    #: claims resolved, while no database means evidence is lost. Only the second is
    #: unrecoverable, so switching off the first must not switch off the second.
    require_adjudicator: bool = True

    @property
    def is_production(self) -> bool:
        return self.env.lower() in ("production", "preview")

    @property
    def claude_enabled(self) -> bool:
        return bool(self.anthropic_api_key)

    @property
    def secondary_enabled(self) -> bool:
        return self.secondary_validation_enabled and bool(self.openai_api_key)

    @property
    def hybrid_lexical_weight(self) -> float:
        return 1.0 - self.hybrid_vector_weight

    #: The value that means "nobody configured this". Compared exactly rather than
    #: sniffing for "localhost", because a legitimate deployment may well run Postgres
    #: on a loopback sidecar.
    UNCONFIGURED_DATABASE_URL: ClassVar[str] = "postgresql+psycopg://ate:ate@localhost:5432/ate"

    @property
    def is_sqlite(self) -> bool:
        return (self.database_url or "").startswith("sqlite")

    @property
    def database_configured(self) -> bool:
        """Whether a durable database was actually chosen.

        SQLite counts. It is a real, file-backed, ACID database that survives a
        restart — the property that matters for reports, which are the evidence that
        content was checked before publication. It is not suitable for *production*
        here (no pgvector, one writer, no connection pooling across serverless
        instances), and `validate_runtime` enforces that separately.
        """
        url = (self.database_url or "").strip()
        return bool(url) and url != self.UNCONFIGURED_DATABASE_URL

    # -- Validation --------------------------------------------------------

    def validate_runtime(self) -> None:
        """Fail fast when the deployment is misconfigured.

        A platform whose entire purpose is refusing to publish unverified claims must
        not quietly start in a state where it cannot verify them. Rather than booting
        and rendering a warning banner — which someone will eventually stop reading —
        a production process with no adjudicator or no durable storage refuses to
        start at all, with a message naming the exact variable to set.

        `strict_dependencies` is what makes local development and CI possible: they
        opt out explicitly, and the opt-out is visible in the environment rather than
        inferred from what happens to be installed.

        `require_adjudicator` exists because those two dependencies fail differently.
        A deployment with no adjudicator is *less capable* — it resolves fewer claims
        and says so on every report. A deployment with no database *loses evidence*,
        silently, which is unrecoverable. Running deterministic-only in production is
        therefore a legitimate choice, but it must not cost durable storage as a side
        effect, so the two are separate switches.
        """
        if not self.strict_dependencies:
            return

        problems: list[str] = []

        if self.require_adjudicator and not self.anthropic_api_key:
            problems.append(
                "ANTHROPIC_API_KEY is not set. The adjudicator is required: without it "
                "claims that need linguistic judgement cannot be resolved, and the "
                "engine would report them as unreviewed. Set the key, or set "
                "ATE_REQUIRE_ADJUDICATOR=false to run the deterministic engine only "
                "— which keeps durable storage and reports its own reduced coverage on "
                "every report."
            )

        if not self.database_configured:
            problems.append(
                "ATE_DATABASE_URL is not set to a reachable database. Durable storage "
                "is required: verification reports are the evidence that content was "
                "checked before publication and must survive a restart. Provision a "
                "Postgres instance (Neon, Vercel Postgres, or RDS) and set the "
                "connection string."
            )
        elif self.is_sqlite:
            problems.append(
                "ATE_DATABASE_URL points at SQLite, which cannot serve this workload in "
                "production: it has no pgvector, permits a single writer, and cannot be "
                "shared across serverless instances. SQLite is supported for local "
                "development only. Use Postgres (Neon, Vercel Postgres, or RDS)."
            )

        if self.jwt_secret == "insecure-development-secret-change-me":
            problems.append(
                "ATE_JWT_SECRET is still the development default. Generate one with: "
                "python -c \"import secrets; print(secrets.token_urlsafe(64))\""
            )

        if problems:
            from app.core.errors import ConfigurationError

            raise ConfigurationError(
                "The Automotive Truth Engine cannot start with this configuration.",
                details={"problems": problems},
            )


def _normalize_pg_url(url: str) -> str:
    """Normalize a managed-Postgres connection string for SQLAlchemy + psycopg 3.

    Neon, Vercel Postgres, Supabase and Heroku all hand out `postgres://` or
    `postgresql://` URLs. SQLAlchemy needs an explicit driver, and psycopg 3 is the
    driver this project pins — without the rewrite it silently tries psycopg2 and
    fails at connect time with a confusing ImportError.

    `pgbouncer=true` is also stripped. Supabase and Prisma put it in copied connection
    strings, but it is not a libpq keyword: psycopg forwards it and the connection dies
    with `invalid connection option "pgbouncer"`. The flag is not lost — `db/session.py`
    detects a transaction pooler from the URL itself and configures the engine for it.
    """
    url = (url or "").strip()
    if url.startswith("sqlite"):
        return url
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://") :]

    if "pgbouncer=" in url:
        base, _, query = url.partition("?")
        kept = [p for p in query.split("&") if p and not p.startswith("pgbouncer=")]
        url = f"{base}?{'&'.join(kept)}" if kept else base
    return url


def load_settings() -> Settings:
    """Build `Settings` from the process environment."""
    knowledge_root = Path(_env("ATE_KNOWLEDGE_ROOT", str(_REPO_ROOT / "knowledge")) or "")
    if not knowledge_root.is_absolute():
        knowledge_root = (_REPO_ROOT / knowledge_root).resolve()

    # Vercel injects VERCEL_ENV; honour it so a deployment cannot accidentally run
    # with development posture just because ATE_ENV was not set in the dashboard.
    env = _env("ATE_ENV") or _env("VERCEL_ENV") or "development"
    strict_default = env.lower() in ("production", "preview")

    # Accept the connection-string names the managed Postgres providers actually set,
    # so a Vercel/Neon integration works without hand-copying variables.
    # Development gets durable storage by default. Falling back to a Postgres URL
    # that is almost never actually listening produced a working-but-forgetful
    # instance; a SQLite file in the repo is real persistence with zero setup.
    default_database_url = (
        Settings.UNCONFIGURED_DATABASE_URL
        if strict_default
        else f"sqlite+pysqlite:///{(_REPO_ROOT / 'backend' / '.data' / 'ate.db')}"
    )
    database_url = (
        _env("ATE_DATABASE_URL")
        or _env("POSTGRES_PRISMA_URL")
        or _env("DATABASE_URL")
        or _env("POSTGRES_URL")
        or default_database_url
    )

    return Settings(
        env=env,
        strict_dependencies=_env_bool("ATE_STRICT_DEPENDENCIES", strict_default),
        require_adjudicator=_env_bool("ATE_REQUIRE_ADJUDICATOR", True),
        log_level=_env("ATE_LOG_LEVEL", "INFO"),
        api_prefix=_env("ATE_API_PREFIX", "/api/v1"),
        jwt_secret=_env("ATE_JWT_SECRET", "insecure-development-secret-change-me"),
        jwt_algorithm=_env("ATE_JWT_ALGORITHM", "HS256"),
        access_token_ttl_minutes=_env_int("ATE_ACCESS_TOKEN_TTL_MINUTES", 30),
        refresh_token_ttl_days=_env_int("ATE_REFRESH_TOKEN_TTL_DAYS", 14),
        open_console=_env_bool("ATE_OPEN_CONSOLE", True),
        database_url=_normalize_pg_url(database_url),
        db_pool_size=_env_int("ATE_DB_POOL_SIZE", 10),
        db_max_overflow=_env_int("ATE_DB_MAX_OVERFLOW", 20),
        redis_url=_env("ATE_REDIS_URL", "redis://localhost:6379/0"),
        knowledge_root=knowledge_root,
        anthropic_api_key=_env("ANTHROPIC_API_KEY"),
        claude_model=_env("ATE_CLAUDE_MODEL", "claude-opus-5"),
        claude_effort=_env("ATE_CLAUDE_EFFORT", "high"),
        claude_max_tokens=_env_int("ATE_CLAUDE_MAX_TOKENS", 16000),
        claude_timeout_seconds=_env_int("ATE_CLAUDE_TIMEOUT_SECONDS", 180),
        openai_api_key=_env("OPENAI_API_KEY"),
        openai_model=_env("ATE_OPENAI_MODEL", "gpt-4o"),
        secondary_validation_enabled=_env_bool("ATE_SECONDARY_VALIDATION_ENABLED", False),
        embedding_backend=_env("ATE_EMBEDDING_BACKEND", "local"),
        embedding_dim=_env_int("ATE_EMBEDDING_DIM", 768),
        retrieval_top_k=_env_int("ATE_RETRIEVAL_TOP_K", 8),
        retrieval_min_score=_env_float("ATE_RETRIEVAL_MIN_SCORE", 0.25),
        hybrid_vector_weight=_env_float("ATE_HYBRID_VECTOR_WEIGHT", 0.6),
        max_verify_workers=_env_int("ATE_MAX_VERIFY_WORKERS", 8),
        verify_min_confidence=_env_float("ATE_VERIFY_MIN_CONFIDENCE", 0.70),
        offer_stale_after_days=_env_int("ATE_OFFER_STALE_AFTER_DAYS", 45),
        current_model_year=_env_int("ATE_CURRENT_MODEL_YEAR", 2026),
        cors_origins=_env_list("ATE_CORS_ORIGINS"),
        s3_endpoint_url=_env("ATE_S3_ENDPOINT_URL"),
        s3_bucket=_env("ATE_S3_BUCKET", "ate-documents"),
        s3_region=_env("ATE_S3_REGION", "us-east-1"),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings singleton. Override in tests via `get_settings.cache_clear()`."""
    return load_settings()
