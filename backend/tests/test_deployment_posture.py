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


def test_every_request_reaches_the_application() -> None:
    """The console is server-rendered at paths the API router does not own."""
    config = json.loads((_REPO / "vercel.json").read_text(encoding="utf-8"))
    sources = {r["source"]: r["destination"] for r in config["rewrites"]}
    assert sources.get("/(.*)") == "/api/index"
