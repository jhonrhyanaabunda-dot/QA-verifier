"""Serverless cold start.

`api/index.py` is the only module Vercel imports, and an exception raised while
importing it becomes `FUNCTION_INVOCATION_FAILED` — a page that names no cause, points
at no variable, and is indistinguishable from a platform outage. That is what a
misconfigured deployment used to produce.

The rule is unchanged: a deployment that cannot verify content does not serve
verification traffic. What these tests pin is that the refusal is *legible* — a 503 that
names each missing variable — and that it is a genuine refusal, not a degraded console
that looks like it works.
"""

from __future__ import annotations

import asyncio
import importlib
import os
import re
import sys
from pathlib import Path
from typing import Any, Optional

_REPO = Path(__file__).resolve().parents[2]


def _cold_start(**environment: Optional[str]) -> Any:
    """Import `api/index.py` fresh under a given environment, returning its ASGI app."""
    from app.core.config import get_settings
    from app.core.di import reset_container
    from app.db.session import reset_engine

    previous = {k: os.environ.get(k) for k in environment}
    managed = (
        "VERCEL_ENV", "ATE_ENV", "ATE_STRICT_DEPENDENCIES", "ANTHROPIC_API_KEY",
        "ATE_DATABASE_URL", "ATE_JWT_SECRET", "ATE_KNOWLEDGE_ROOT",
    )
    previous.update({k: os.environ.get(k) for k in managed})

    try:
        for key in managed:
            os.environ.pop(key, None)
        for key, value in environment.items():
            if value is not None:
                os.environ[key] = value

        get_settings.cache_clear()
        reset_container()
        reset_engine()

        if str(_REPO) not in sys.path:
            sys.path.insert(0, str(_REPO))
        sys.modules.pop("api.index", None)
        sys.modules.pop("api", None)
        return importlib.import_module("api.index").app
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        get_settings.cache_clear()
        reset_container()
        reset_engine()
        sys.modules.pop("api.index", None)
        sys.modules.pop("api", None)


def _get(app: Any, path: str = "/", accept: bytes = b"text/html") -> tuple[int, str, str]:
    """Drive the ASGI app directly. Returns (status, content-type, body)."""
    captured: dict[str, Any] = {"body": ""}

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            captured["status"] = message["status"]
            headers = {k.decode(): v.decode() for k, v in message["headers"]}
            captured["content_type"] = headers.get("content-type", "")
        else:
            captured["body"] += message.get("body", b"").decode()

    scope = {
        "type": "http",
        "path": path,
        "method": "GET",
        "headers": [(b"accept", accept)],
        "query_string": b"",
    }
    asyncio.run(app(scope, receive, send))
    return captured["status"], captured.get("content_type", ""), captured["body"]


def _text(html: str) -> str:
    return re.sub(r"<[^>]+>", " ", re.sub(r"<style>.*?</style>", "", html, flags=re.S))


# ---------------------------------------------------------------------------


def test_a_misconfigured_deployment_imports_instead_of_crashing() -> None:
    """The whole point: no exception escapes module import."""
    app = _cold_start(VERCEL_ENV="production")
    assert app is not None
    assert callable(app)


def test_the_refusal_names_every_missing_variable() -> None:
    app = _cold_start(VERCEL_ENV="production")
    status, content_type, body = _get(app)

    assert status == 503, "An unconfigured deployment must refuse, not serve."
    assert content_type.startswith("text/html")

    text = _text(body)
    for variable in ("ANTHROPIC_API_KEY", "ATE_DATABASE_URL", "ATE_JWT_SECRET"):
        assert variable in text, f"The diagnostic does not mention {variable}."


def test_the_refusal_explains_what_each_variable_is_for() -> None:
    """A name alone still sends the operator to the documentation."""
    text = _text(_get(_cold_start(VERCEL_ENV="production"))[2])
    assert "adjudicator" in text.lower()
    assert "postgres" in text.lower()
    assert "secrets.token_urlsafe" in text


def test_the_refusal_never_prints_a_configured_value() -> None:
    """Names are diagnostic; values are secrets."""
    secret = "super-secret-value-that-must-never-be-rendered"
    app = _cold_start(VERCEL_ENV="production", ATE_JWT_SECRET=secret)
    assert secret not in _get(app)[2]


def test_api_clients_get_json_not_a_web_page() -> None:
    app = _cold_start(VERCEL_ENV="production")
    status, content_type, body = _get(app, "/api/v1/reports", accept=b"application/json")

    assert status == 503
    assert content_type.startswith("application/json")

    import json

    envelope = json.loads(body)["error"]
    assert envelope["code"] == "configuration_error"
    assert envelope["details"]["problems"], "The envelope carries no diagnosis."


def test_nothing_is_served_that_could_pass_for_a_working_console() -> None:
    """A legible refusal is not a degraded UI. No route answers with content."""
    app = _cold_start(VERCEL_ENV="production")
    for path in ("/", "/reports", "/clients", "/console/admin", "/api/v1/clients"):
        status, _, body = _get(app, path)
        assert status == 503, f"{path} answered {status}"
        assert "Verification dashboard" not in body
        assert "Truth Score" not in body


def test_a_configured_deployment_builds_the_real_application() -> None:
    """The refusal must not become the normal outcome."""
    app = _cold_start(
        ATE_ENV="development",
        ATE_STRICT_DEPENDENCIES="false",
        ATE_JWT_SECRET="a-sufficiently-long-secret-for-this-check-0123456789",
        ATE_KNOWLEDGE_ROOT=str(Path(__file__).resolve().parent / "fixtures" / "knowledge"),
    )
    assert app.__class__.__module__.startswith("fastapi"), f"Got {type(app)} instead of FastAPI."

    paths = {route.path for route in app.routes}
    assert "/" in paths, "The console is not mounted."
    assert any(p.startswith("/api/v1") for p in paths), "The API is not mounted."


def test_module_import_stays_far_inside_the_platform_init_budget() -> None:
    """Cold-start work belongs in the request phase, not module import.

    The initialisation phase is capped (~10s on AWS) and terminated *without* running
    Python — no exception, no traceback, nothing the handler above can report. It
    surfaces as a bare FUNCTION_INVOCATION_FAILED. Opening a cross-region database
    connection at import is enough on its own to spend most of that budget, so the
    expensive work is deferred to the first request, which has the full maxDuration.
    """
    import time

    started = time.perf_counter()
    app = _cold_start(
        ATE_ENV="development",
        ATE_STRICT_DEPENDENCIES="false",
        ATE_JWT_SECRET="a-sufficiently-long-secret-for-this-check-0123456789",
        ATE_KNOWLEDGE_ROOT=str(Path(__file__).resolve().parent / "fixtures" / "knowledge"),
    )
    elapsed = time.perf_counter() - started

    assert app.__class__.__module__.startswith("fastapi")
    assert elapsed < 5.0, (
        f"Module import took {elapsed:.1f}s. Anything approaching the platform's ~10s "
        "init cap risks an unreportable cold-start kill; move the work into warm-up."
    )


def test_the_knowledge_index_is_not_built_during_import() -> None:
    """The specific guard: importing must not touch retrieval or the database."""
    app = _cold_start(
        ATE_ENV="development",
        ATE_STRICT_DEPENDENCIES="false",
        ATE_JWT_SECRET="a-sufficiently-long-secret-for-this-check-0123456789",
        ATE_KNOWLEDGE_ROOT=str(Path(__file__).resolve().parent / "fixtures" / "knowledge"),
    )
    from app.core.di import get_container

    # `store` and the retrieval index are cached_property//lazy; if import had built
    # them, they would already be materialised on the container.
    container = get_container()
    assert "store" not in container.__dict__, "The database was opened during import."

    # And the app must still work — the warm-up has to actually run on first request.
    from fastapi.testclient import TestClient

    assert TestClient(app).get("/health").status_code == 200


def test_the_refusal_is_a_real_application_object() -> None:
    """The platform's builder must recognise `app`, in every configuration.

    The builder inspects this module to discover the ASGI app, and it does so with none
    of the deployment's environment variables set — which is exactly the
    configuration-error path. A bare callable it does not recognise fails the *build*,
    so the fix never ships and the last good build keeps serving. That failure mode is
    invisible from the running site: it looks identical to the crash it replaced.
    """
    refusing = _cold_start(VERCEL_ENV="production")
    configured = _cold_start(
        ATE_ENV="development",
        ATE_STRICT_DEPENDENCIES="false",
        ATE_JWT_SECRET="a-sufficiently-long-secret-for-this-check-0123456789",
        ATE_KNOWLEDGE_ROOT=str(Path(__file__).resolve().parent / "fixtures" / "knowledge"),
    )

    for label, app in (("misconfigured", refusing), ("configured", configured)):
        module = type(app).__module__
        assert module.startswith(("starlette", "fastapi")), (
            f"The {label} app is a {type(app).__name__} from {module}. Both paths must "
            "produce an application object the builder can identify."
        )
        assert hasattr(app, "routes"), f"The {label} app exposes no routes."


def test_the_entrypoint_binds_app_at_module_level() -> None:
    """Reproduces Vercel's build-time scan of `api/index.py`.

    The FastAPI builder locates the application by *statically* parsing this file for a
    top-level binding named `app`. It never imports the module, so a binding nested in
    `try`/`except`, `if`, or a function is invisible to it and the build fails with
    "does not define a top-level app".

    That failure is silent from the outside: the last successful build keeps serving, so
    the site shows the previous behaviour and every fix appears not to work. Four
    consecutive deployments failed this way before it was found — which is why the
    check is mechanical rather than a comment asking the next person to be careful.
    """
    import ast

    source = (_REPO / "api" / "index.py").read_text(encoding="utf-8")
    module = ast.parse(source)

    bindings = [
        node
        for node in module.body                       # module.body == top level only
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name) and target.id == "app"
    ]

    assert bindings, (
        "api/index.py has no top-level `app = ...` statement. Vercel's builder parses "
        "this file without importing it, so the binding must sit at module level — not "
        "inside try/except, if, or a function. Put the error handling in a helper and "
        "bind only its result."
    )
