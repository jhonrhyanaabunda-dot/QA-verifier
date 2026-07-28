"""Database engine and session management.

Imported lazily by the API layer so the deterministic core stays runnable without
SQLAlchemy installed. `get_session` is the FastAPI dependency; `session_scope` is the
context manager for workers and scripts.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Any, Iterator, Optional

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

_engine: Optional[Any] = None
_session_factory: Optional[Any] = None


def get_engine(settings: Optional[Settings] = None) -> Any:
    """Process-wide engine, created on first use."""
    global _engine
    if _engine is not None:
        return _engine

    from sqlalchemy import create_engine

    settings = settings or get_settings()
    url = settings.database_url

    kwargs: dict[str, Any] = {"pool_pre_ping": True, "future": True}
    if url.startswith("sqlite"):
        # SQLite rejects pool sizing. `check_same_thread=False` is required because
        # claims are adjudicated across a thread pool and any of those threads may
        # write a run update.
        kwargs["connect_args"] = {"check_same_thread": False}
        _ensure_sqlite_directory(url)
    elif uses_transaction_pooler(url):
        from sqlalchemy.pool import NullPool

        # Behind a transaction pooler (Supabase :6543, PgBouncer, Neon's pooled
        # endpoint) a connection is handed to a different backend between statements.
        # Two consequences, both silent until they are not:
        #
        #  * Server-side prepared statements do not survive. psycopg 3 starts preparing
        #    after five executions, so the failure appears only once a deployment has
        #    warmed up — `prepared statement "_pg3_0" already exists`.
        #  * Pooling on top of pooling wastes connections. The pooler is the pool;
        #    NullPool lets it do its job instead of holding backends open per instance.
        kwargs["connect_args"] = {"prepare_threshold": None}
        kwargs["poolclass"] = NullPool
        kwargs.pop("pool_pre_ping", None)
        logger.info("Transaction pooler detected; prepared statements disabled.")
    else:
        kwargs.update(pool_size=settings.db_pool_size, max_overflow=settings.db_max_overflow)

    _engine = create_engine(url, **kwargs)

    if url.startswith("sqlite"):
        # Development convenience: create the schema on first use so a local instance
        # has durable storage with no setup step. Postgres deliberately does NOT do
        # this — there, Alembic owns the schema so every change is reviewable.
        _bootstrap_sqlite_schema(_engine)

    logger.info("Database engine created for %s", _safe_url(url))
    return _engine


#: Hosts and ports that mean "a transaction pooler sits between us and Postgres".
#: Port 6543 is Supabase's transaction pooler; 5432 on the same host is session mode,
#: which keeps one backend per connection and needs none of this.
_POOLER_MARKERS = (":6543", "pgbouncer=true", "-pooler.")


def uses_transaction_pooler(url: str) -> bool:
    """Whether this connection string points at a transaction-mode pooler."""
    lowered = url.lower()
    return any(marker in lowered for marker in _POOLER_MARKERS)


def _ensure_sqlite_directory(url: str) -> None:
    from pathlib import Path

    path = url.split("///", 1)[-1]
    if path and path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)


def _bootstrap_sqlite_schema(engine: Any) -> None:
    from app.db.models import Base

    Base.metadata.create_all(bind=engine, checkfirst=True)


def _safe_url(url: str) -> str:
    """Never log credentials."""
    return url.split("@")[-1] if "@" in url else url


def get_session_factory(settings: Optional[Settings] = None) -> Any:
    global _session_factory
    if _session_factory is None:
        from sqlalchemy.orm import sessionmaker

        _session_factory = sessionmaker(
            bind=get_engine(settings), autoflush=False, expire_on_commit=False, future=True
        )
    return _session_factory


def get_session() -> Iterator[Any]:
    """FastAPI dependency. Commits on success, rolls back on any exception."""
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@contextmanager
def session_scope() -> Iterator[Any]:
    """Transactional scope for workers and CLI scripts."""
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def create_all() -> None:
    """Create every table directly. For tests and local bootstrapping only —
    production schema changes go through Alembic so they are reviewable."""
    from app.db.models import Base

    Base.metadata.create_all(bind=get_engine())


def reset_engine() -> None:
    """Drop cached engine and session factory (tests, config changes)."""
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _session_factory = None
