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
