"""Deployment posture.

These tests pin the guarantee that replaced the old warning banners: a production
deployment cannot start in a state where it is unable to verify content. The failure
mode this prevents is a platform that boots, looks healthy, renders a banner nobody
reads, and quietly stops adjudicating claims.
"""

from __future__ import annotations

from app.core.config import Settings, _normalize_pg_url
from app.core.errors import ConfigurationError

NEON = "postgresql+psycopg://u:p@ep-cool-a1b2.eu-central-1.aws.neon.tech/ate?sslmode=require"
SECRET = "a-real-secret-value-of-sufficient-length-for-production"


def _settings(**overrides) -> Settings:
    base = dict(
        env="production",
        strict_dependencies=True,
        anthropic_api_key="sk-ant-test",
        database_url=NEON,
        jwt_secret=SECRET,
    )
    base.update(overrides)
    return Settings(**base)


# --- fail fast --------------------------------------------------------------


def test_production_without_an_adjudicator_refuses_to_start() -> None:
    try:
        _settings(anthropic_api_key=None).validate_runtime()
    except ConfigurationError as exc:
        problems = " ".join(exc.details["problems"])
        assert "ANTHROPIC_API_KEY" in problems
        return
    raise AssertionError("Production started with no adjudicator configured.")


def test_production_without_a_database_refuses_to_start() -> None:
    try:
        _settings(database_url="postgresql+psycopg://ate:ate@localhost:5432/ate").validate_runtime()
    except ConfigurationError as exc:
        problems = " ".join(exc.details["problems"])
        assert "ATE_DATABASE_URL" in problems
        return
    raise AssertionError("Production started with no durable storage.")


def test_production_with_the_default_jwt_secret_refuses_to_start() -> None:
    try:
        _settings(jwt_secret="insecure-development-secret-change-me").validate_runtime()
    except ConfigurationError as exc:
        assert "ATE_JWT_SECRET" in " ".join(exc.details["problems"])
        return
    raise AssertionError("Production started with the development signing secret.")


def test_every_problem_is_reported_at_once() -> None:
    """One restart per missing variable is a miserable deployment loop."""
    try:
        _settings(
            anthropic_api_key=None,
            database_url="postgresql+psycopg://ate:ate@localhost:5432/ate",
            jwt_secret="insecure-development-secret-change-me",
        ).validate_runtime()
    except ConfigurationError as exc:
        assert len(exc.details["problems"]) == 3, exc.details
        return
    raise AssertionError("Misconfigured production started.")


def test_a_correctly_configured_production_starts() -> None:
    _settings().validate_runtime()  # must not raise


# --- declared development posture -------------------------------------------


def test_relaxed_posture_permits_a_deterministic_environment() -> None:
    """CI and local development opt out explicitly; nothing is inferred."""
    Settings(
        env="development",
        strict_dependencies=False,
        anthropic_api_key=None,
        database_url="postgresql+psycopg://ate:ate@localhost:5432/ate",
    ).validate_runtime()


def test_preview_deployments_are_held_to_production_standards() -> None:
    """A preview that cannot verify would green-light content on its way to prod."""
    settings = Settings(env="preview", strict_dependencies=True, anthropic_api_key=None)
    assert settings.is_production
    try:
        settings.validate_runtime()
    except ConfigurationError:
        return
    raise AssertionError("A preview deployment started without an adjudicator.")


# --- managed-Postgres connection strings ------------------------------------


def test_managed_postgres_urls_are_normalized_for_psycopg3() -> None:
    """Neon, Vercel, Supabase and Heroku all hand out driver-less URLs."""
    for raw in (
        "postgres://u:p@host/db",
        "postgresql://u:p@host/db",
        "postgresql+psycopg://u:p@host/db",
    ):
        assert _normalize_pg_url(raw).startswith("postgresql+psycopg://"), raw


def test_query_parameters_survive_normalization() -> None:
    """Neon requires sslmode=require; dropping it turns into a connection failure."""
    assert "sslmode=require" in _normalize_pg_url("postgres://u:p@host/db?sslmode=require")


def test_localhost_is_not_treated_as_configured_storage() -> None:
    assert not Settings(database_url="postgresql+psycopg://ate:ate@localhost:5432/ate").database_configured
    assert Settings(database_url=NEON).database_configured


# ---------------------------------------------------------------------------
# Platform configuration
#
# `vercel.json` is validated by Vercel against a published JSON Schema with
# `additionalProperties: false`. A file can therefore be perfectly valid JSON, review
# cleanly, and still be rejected at deploy time — which is exactly what happened to a
# `"//"` key used as a comment. These tests assert the properties Vercel enforces, so
# that class of failure surfaces here instead of in a deployment.
# ---------------------------------------------------------------------------

import json
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]

#: Every key Vercel accepts at the top level of vercel.json. JSON has no comment
#: syntax, and Vercel does not tolerate a stand-in for one.
_ALLOWED_TOP_LEVEL = {
    "$schema", "buildCommand", "cleanUrls", "crons", "devCommand", "framework",
    "functions", "git", "headers", "ignoreCommand", "images", "installCommand",
    "outputDirectory", "public", "redirects", "regions", "rewrites", "trailingSlash",
}

_VERCEL_CONFIGS = ("vercel.json", "frontend/vercel.json")


def test_vercel_configs_are_parseable() -> None:
    for name in _VERCEL_CONFIGS:
        path = _REPO / name
        assert path.exists(), f"{name} is missing."
        json.loads(path.read_text(encoding="utf-8"))  # raises with the offending line


def test_vercel_configs_carry_no_keys_the_platform_rejects() -> None:
    for name in _VERCEL_CONFIGS:
        config = json.loads((_REPO / name).read_text(encoding="utf-8"))
        unknown = sorted(set(config) - _ALLOWED_TOP_LEVEL)
        assert not unknown, (
            f"{name} declares {unknown}, which Vercel rejects with "
            f"'should NOT have additional property'. Document intent in "
            f"docs/DEPLOYMENT_VERCEL.md instead — vercel.json has no comment syntax."
        )


def test_the_api_function_bundles_the_code_and_knowledge_it_needs() -> None:
    """A function that cannot see the knowledge base resolves every claim UNSUPPORTED."""
    config = json.loads((_REPO / "vercel.json").read_text(encoding="utf-8"))
    entry = config["functions"]["api/index.py"]

    included = entry["includeFiles"]
    assert "backend/app/**" in included
    assert "knowledge/**" in included
    assert 128 <= entry["memory"] <= 10240

    # An explicit runtime pin is deliberately absent: files under api/ are detected by
    # extension, and pinning a version ages into a build failure the moment Vercel
    # retires it.
    assert "runtime" not in entry, "Remove the runtime pin; auto-detection stays current."


def test_no_catch_all_rewrite_rediredirects_every_path_to_one_route() -> None:
    """A catch-all rewrite now destroys routing rather than enabling it.

    Vercel detects this project as a FastAPI backend framework and routes every request
    to the ASGI app itself, so no rewrite is needed. Worse, a rewrite in that mode
    passes the *rewritten* path to the application: `/(.*) -> /api/index` makes the app
    see the literal string "/api/index" for every request, and every page 404s. The
    console is server-rendered across many paths, so this is not a corner case.
    """
    config = json.loads((_REPO / "vercel.json").read_text(encoding="utf-8"))

    for rule in config.get("rewrites", []):
        assert rule.get("source") not in ("/(.*)", "/(.*)/", "/:path*"), (
            f"A catch-all rewrite to {rule.get('destination')!r} is present. Under "
            "framework routing the application receives the destination path, not the "
            "requested one, so every route 404s."
        )


# ---------------------------------------------------------------------------
# Managed Postgres
# ---------------------------------------------------------------------------


def test_managed_postgres_urls_are_rewritten_for_psycopg() -> None:
    """Every provider hands out a URL SQLAlchemy cannot use as-is."""
    from app.core.config import _normalize_pg_url

    for given in (
        "postgres://u:p@ep-x.neon.tech/ate",                      # Neon, Heroku
        "postgresql://u:p@db.abc.supabase.co:5432/postgres",      # Supabase direct
    ):
        assert _normalize_pg_url(given).startswith("postgresql+psycopg://"), given


def test_the_pgbouncer_flag_is_stripped_rather_than_forwarded() -> None:
    """`pgbouncer=true` is not a libpq keyword; forwarding it kills the connection."""
    from app.core.config import _normalize_pg_url

    url = _normalize_pg_url(
        "postgresql://u:p@aws-0-us-east-1.pooler.supabase.com:6543/postgres"
        "?pgbouncer=true&sslmode=require"
    )
    assert "pgbouncer" not in url
    assert "sslmode=require" in url, "Stripping one parameter must not drop the others."

    only = _normalize_pg_url("postgresql://u:p@host:6543/db?pgbouncer=true")
    assert only.endswith("/db"), f"A dangling '?' was left behind: {only}"


def test_a_transaction_pooler_is_recognised_from_the_url() -> None:
    """Prepared statements have to be off behind one, and on everywhere else."""
    from app.db.session import uses_transaction_pooler

    pooled = (
        "postgresql+psycopg://u:p@aws-0-us-east-1.pooler.supabase.com:6543/postgres",
        "postgresql+psycopg://u:p@host/db?pgbouncer=true",
        "postgresql+psycopg://u:p@ep-x-pooler.neon.tech/ate",
    )
    direct = (
        "postgresql+psycopg://u:p@db.abc.supabase.co:5432/postgres",
        "postgresql+psycopg://u:p@aws-0-us-east-1.pooler.supabase.com:5432/postgres",
        "postgresql+psycopg://ate:ate@localhost:5432/ate",
    )
    for url in pooled:
        assert uses_transaction_pooler(url), f"Missed a pooler: {url}"
    for url in direct:
        assert not uses_transaction_pooler(url), f"False positive: {url}"


def test_the_pasteable_schema_covers_every_table() -> None:
    """`alembic/schema.sql` is how a database gets created without a local toolchain.

    It is generated, so it goes stale silently — a new model would simply be missing
    from it, and the failure would land at runtime as a missing relation.
    """
    from app.db.models import Base

    sql = (_REPO / "backend" / "alembic" / "schema.sql").read_text(encoding="utf-8")

    missing = [t for t in Base.metadata.tables if f"CREATE TABLE {t} " not in sql]
    assert not missing, (
        f"schema.sql is missing {missing}. Regenerate it: cd backend && "
        "ATE_DATABASE_URL=postgresql+psycopg://u:p@localhost:5432/ate "
        "python3 -m alembic upgrade head --sql > alembic/schema.sql"
    )

    assert "CREATE EXTENSION IF NOT EXISTS vector" in sql, "pgvector is not enabled."
    assert "INSERT INTO alembic_version" in sql, (
        "Without the version row, a later `alembic upgrade` would replay 0001 and fail."
    )


# ---------------------------------------------------------------------------
# Deterministic-only production
# ---------------------------------------------------------------------------


def test_production_without_an_adjudicator_is_refused_by_default() -> None:
    """Silence is not consent: running without an adjudicator must be chosen."""
    from app.core.errors import ConfigurationError

    try:
        _settings(anthropic_api_key=None).validate_runtime()
    except ConfigurationError as exc:
        assert any("ANTHROPIC_API_KEY" in p for p in exc.details["problems"])
    else:
        raise AssertionError("A missing adjudicator was accepted without being opted out of.")


def test_the_adjudicator_can_be_opted_out_of_explicitly() -> None:
    _settings(anthropic_api_key=None, require_adjudicator=False).validate_runtime()


def test_opting_out_of_the_adjudicator_does_not_opt_out_of_the_database() -> None:
    """The distinction the two switches exist to preserve.

    No adjudicator resolves fewer claims and says so. No database loses evidence,
    silently. Relaxing the first must never relax the second.
    """
    from app.core.errors import ConfigurationError

    try:
        _settings(
            anthropic_api_key=None,
            require_adjudicator=False,
            database_url="sqlite+pysqlite:///./ate.db",
        ).validate_runtime()
    except ConfigurationError as exc:
        problems = " ".join(exc.details["problems"])
        assert "SQLite" in problems
        assert "ANTHROPIC_API_KEY" not in problems, "The wrong requirement was relaxed."
    else:
        raise AssertionError("Durable storage was waived along with the adjudicator.")


def test_a_deterministic_deployment_still_enforces_its_other_requirements() -> None:
    from app.core.errors import ConfigurationError

    try:
        _settings(
            anthropic_api_key=None,
            require_adjudicator=False,
            jwt_secret="insecure-development-secret-change-me",
        ).validate_runtime()
    except ConfigurationError as exc:
        assert any("ATE_JWT_SECRET" in p for p in exc.details["problems"])
    else:
        raise AssertionError("The development JWT secret was accepted in production.")
