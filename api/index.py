"""Vercel serverless entrypoint.

Vercel's Python runtime discovers a module under `api/` and serves the ASGI callable
named `app`. Everything of substance lives in `backend/app`; this file only puts that
package on the import path, validates the deployment, and warms the knowledge index.

**Why this file no longer simply crashes on a bad configuration.** Refusing to serve
verification traffic when the platform cannot actually verify is correct, and that rule
is unchanged. But raising during module import turns every request into an opaque
`FUNCTION_INVOCATION_FAILED`, which tells the operator nothing and a visitor less. The
failure is deterministic and self-diagnosing — the settings object already knows exactly
which variables are missing — so this module catches it and serves a legible **503**
naming each one instead.

The distinction that matters: a 503 setup page cannot be mistaken for a working console.
Nothing verifies, nothing is stored, no endpoint answers with content. The refusal is
identical; only its readability changes.

The diagnostic names environment variables, never their values.
"""

from __future__ import annotations

import html
import json
import logging
import sys
import traceback
from pathlib import Path
from typing import Any, Awaitable, Callable

# `backend/` is the package root; on Vercel the repository is mounted read-only at
# /var/task, so this resolves the same way locally and in the deployment.
_BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

logger = logging.getLogger("ate.vercel")


# ---------------------------------------------------------------------------
# Refusal application
# ---------------------------------------------------------------------------

#: What each required setting is for. Shown on the setup page so a deployment can be
#: fixed without leaving the browser to go and find the documentation.
_VARIABLE_HELP: dict[str, str] = {
    "ANTHROPIC_API_KEY": (
        "The adjudicator. Without it, no claim can be judged against retrieved evidence."
    ),
    "ATE_DATABASE_URL": (
        "Postgres connection string. Reports are the record that content was checked "
        "before publication, so they have to outlive a single function instance."
    ),
    "ATE_JWT_SECRET": (
        "Signing key for session tokens. Generate one with: "
        'python3 -c "import secrets; print(secrets.token_urlsafe(64))"'
    ),
}

_SETUP_CSS = """
*{box-sizing:border-box}
body{margin:0;font:15px/1.6 ui-sans-serif,-apple-system,"Segoe UI",Roboto,sans-serif;
background:#0b0d10;color:#e6e9ef;-webkit-font-smoothing:antialiased}
.wrap{max-width:760px;margin:0 auto;padding:64px 24px}
h1{font-size:24px;margin:0 0 8px;letter-spacing:-.01em}
.sub{color:#9aa4b2;margin:0 0 32px}
.card{background:#12151a;border:1px solid #232833;border-radius:12px;padding:24px;margin-bottom:16px}
.item{padding:16px 0;border-bottom:1px solid #1c212b}
.item:first-child{padding-top:0}.item:last-child{border-bottom:0;padding-bottom:0}
code{font:13px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace;background:#1b202a;
border:1px solid #262c38;border-radius:5px;padding:2px 6px;color:#8ec8ff}
.why{color:#9aa4b2;margin:6px 0 0;font-size:14px}
.tag{display:inline-block;font-size:11px;font-weight:600;letter-spacing:.05em;
text-transform:uppercase;color:#ffb4b4;background:#2a1618;border:1px solid #472024;
border-radius:999px;padding:3px 10px;margin-bottom:20px}
.foot{color:#6b7482;font-size:13px;margin-top:28px}
pre{white-space:pre-wrap;word-break:break-word;color:#c5cbd6;font-size:12.5px;margin:0}
@media(prefers-color-scheme:light){
body{background:#fbfcfd;color:#11151b}.sub,.why{color:#5c6673}
.card{background:#fff;border-color:#e3e8ef}.item{border-color:#eef1f5}
code{background:#f2f5f9;border-color:#e3e8ef;color:#0b5cad}
.foot{color:#8792a2}pre{color:#3d4653}}
"""


def _setup_page(title: str, lead: str, problems: list[str], detail: str = "") -> str:
    items = []
    for problem in problems:
        variable = next((name for name in _VARIABLE_HELP if problem.startswith(name)), None)
        why = f'<p class="why">{html.escape(_VARIABLE_HELP[variable])}</p>' if variable else ""
        items.append(f'<div class="item"><code>{html.escape(problem)}</code>{why}</div>')

    body = f'<div class="card">{"".join(items)}</div>' if items else ""
    trace = f'<div class="card"><pre>{html.escape(detail)}</pre></div>' if detail else ""

    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{html.escape(title)} · Automotive Truth Engine</title>"
        f"<style>{_SETUP_CSS}</style></head><body><div class=\"wrap\">"
        '<span class="tag">Not serving traffic</span>'
        f'<h1>{html.escape(title)}</h1><p class="sub">{html.escape(lead)}</p>'
        f"{body}{trace}"
        '<p class="foot">Set these in <strong>Vercel &rarr; Settings &rarr; Environment '
        "Variables</strong> for both Production and Preview, then redeploy. The platform "
        "refuses to verify content it cannot fully check, so it will keep returning this "
        "page until the configuration is complete.</p></div></body></html>"
    )


def _refusing_app(
    title: str, lead: str, problems: list[str], detail: str = ""
) -> Any:
    """An application answering every request with the same legible 503.

    Returns a real Starlette application rather than a bare ASGI callable. The
    platform's builder inspects this module to discover the app, and it does so with
    none of the deployment's environment variables set — which is precisely the
    configuration-error path. An object it does not recognise as an application fails
    the *build*, so the fix never ships and the last good build keeps serving. Being a
    first-class app object costs nothing and removes that whole class of failure.

    Falls back to a hand-written ASGI callable if Starlette itself cannot be imported,
    since one thing this has to survive is a broken dependency install.
    """
    page_text = _setup_page(title, lead, problems, detail)
    body = {
        "error": {
            "code": "configuration_error",
            "message": lead,
            "details": {"problems": problems},
        }
    }
    headers = {"cache-control": "no-store", "retry-after": "120"}

    try:
        from starlette.applications import Starlette
        from starlette.requests import Request
        from starlette.responses import HTMLResponse, JSONResponse
        from starlette.routing import Route

        async def endpoint(request: Request) -> Any:
            wants_json = request.url.path.startswith("/api/") or "application/json" in (
                request.headers.get("accept") or ""
            )
            if wants_json:
                return JSONResponse(body, status_code=503, headers=headers)
            return HTMLResponse(page_text, status_code=503, headers=headers)

        methods = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]
        return Starlette(routes=[Route("/{path:path}", endpoint, methods=methods)])
    except Exception:  # noqa: BLE001
        logger.warning("Starlette unavailable; falling back to a raw ASGI refusal.")
        return _raw_refusing_app(page_text, body)


def _raw_refusing_app(page_text: str, body: dict[str, Any]) -> Callable[..., Any]:
    """Last-resort refusal that depends on nothing but the standard library."""
    page = page_text.encode("utf-8")
    envelope = json.dumps(body).encode("utf-8")

    async def application(
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        if scope["type"] != "http":
            return

        # API clients get JSON, browsers get the page. Same status either way.
        accept = dict(scope.get("headers") or {}).get(b"accept", b"")
        wants_json = scope.get("path", "/").startswith("/api/") or b"application/json" in accept
        payload, media = (
            (envelope, b"application/json")
            if wants_json
            else (page, b"text/html; charset=utf-8")
        )

        await send(
            {
                "type": "http.response.start",
                "status": 503,
                "headers": [
                    (b"content-type", media),
                    (b"content-length", str(len(payload)).encode()),
                    (b"cache-control", b"no-store"),
                    (b"retry-after", b"120"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": payload})

    return application


# ---------------------------------------------------------------------------
# Cold start
# ---------------------------------------------------------------------------


def _build() -> Any:
    # Only config and errors are imported before validation. Importing `app.main`
    # constructs the application at module scope, which validates again and would raise
    # past this handler — the diagnostic has to run first to be of any use.
    from app.core.config import get_settings
    from app.core.errors import ConfigurationError

    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )

    try:
        # Decided before the app exists rather than per-request: a deployment that
        # cannot verify content must not accept verification traffic at all.
        settings.validate_runtime()
    except ConfigurationError as exc:
        problems = list(exc.details.get("problems") or [])
        for problem in problems:
            logger.error("Configuration: %s", problem)
        return _refusing_app(
            "Deployment is not configured",
            "The Automotive Truth Engine will not start until these are set.",
            problems,
        )

    from app.main import configure_logging, create_app

    configure_logging(settings.log_level)
    application = create_app()

    # Indexing the knowledge base and opening the database happen on the first
    # *request*, not here.
    #
    # Module import runs in the platform's initialisation phase, which AWS caps at
    # about ten seconds and terminates without running any Python — no exception, no
    # traceback, no chance for the handler below to report anything. The result is the
    # bare `FUNCTION_INVOCATION_FAILED` the operator cannot act on. Opening a
    # cross-region database connection there (functions in Singapore, database in
    # Sydney) is enough on its own to spend most of that budget.
    #
    # A request has the function's full `maxDuration`, so the same work is safe there,
    # and a failure during it produces a diagnosis instead of a dead instance. The cost
    # is that one request per instance pays for the warm-up.
    _install_warmup(application)
    logger.info("Application constructed; knowledge index warms on first request.")
    return application


def _install_warmup(application: Any) -> None:
    """Run the expensive initialisation once, on the first request to reach a worker."""
    from starlette.responses import HTMLResponse, JSONResponse

    from app.core.errors import ConfigurationError

    state = {"warm": False}

    @application.middleware("http")
    async def warm_once(request: Any, call_next: Any) -> Any:  # noqa: ANN401
        if not state["warm"]:
            from app.core.di import get_container

            try:
                container = get_container()
                stats = container.knowledge_base.stats()
                container.retrieval.index()
                # Touching the store opens the database connection, so an unreachable
                # database is diagnosed here rather than surfacing later as a 500 on
                # whichever request happened to need storage first.
                storage = "postgres" if container.store.persistent else "in-memory"
            except ConfigurationError as exc:
                logger.error("Configuration: %s", exc)
                problems = list(exc.details.get("problems") or ()) + [
                    str(v) for k, v in exc.details.items() if k != "problems"
                ]
                if request.url.path.startswith("/api/"):
                    return JSONResponse(
                        status_code=503,
                        content={
                            "error": {
                                "code": "configuration_error",
                                "message": exc.message,
                                "details": {"problems": problems},
                            }
                        },
                    )
                return HTMLResponse(
                    status_code=503,
                    content=_setup_page("Deployment is not configured", exc.message, problems),
                )

            state["warm"] = True
            logger.info(
                "Warm-up complete — %s dealership(s), %s record(s), adjudicator=%s, storage=%s",
                stats["clients"],
                stats["records"],
                container.llm.name if container.llm.available else "deterministic-only",
                storage,
            )
        return await call_next(request)


def _entrypoint() -> Any:
    """Build the application, or an application that explains why it could not be."""
    try:
        return _build()
    except Exception as exc:  # noqa: BLE001
        # A missing dependency, an unreadable knowledge file, a database URL that
        # parses but does not connect. Serving the traceback beats
        # FUNCTION_INVOCATION_FAILED, which is indistinguishable from a platform outage
        # and sends the operator to look in entirely the wrong place.
        logger.exception("Cold start failed")
        return _refusing_app(
            "Cold start failed",
            f"{type(exc).__name__}: {exc}",
            [],
            detail="".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
        )


#: The deployment entrypoint.
#:
#: This assignment must stay a plain module-level statement. Vercel's FastAPI builder
#: finds the application by *statically* scanning this file for a top-level binding
#: named `app`; it never imports the module to look. Wrapping the assignment in
#: `try`/`except` — which is where the error handling above used to live — hides it from
#: that scan, and the build fails with "does not define a top-level app". The failure is
#: invisible from the running site, because the last successful build keeps serving:
#: every deployment for three days failed this way while the site showed a stale crash.
#: Hence the try/except lives inside `_entrypoint()` and only its result is bound here.
app = _entrypoint()
