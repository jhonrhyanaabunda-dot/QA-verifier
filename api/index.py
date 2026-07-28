"""Vercel serverless entrypoint.

Vercel's Python runtime discovers a module under `api/` and serves the ASGI callable
named `app`. Everything of substance lives in `backend/app`; this file only puts that
package on the import path and validates the deployment before the first request.

Two things happen here that do not happen in the local server:

* **Configuration is validated at import time.** A misconfigured deployment fails
  during the cold start, so Vercel surfaces it as a failed function rather than
  serving a working-looking UI that cannot actually verify anything.
* **The knowledge base is loaded and indexed during the cold start**, outside the
  request path, so the first user of a new instance does not pay for it.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

# `backend/` is the package root; on Vercel the repository is mounted read-only at
# /var/task, so this resolves the same way locally and in the deployment.
_BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from app.core.config import get_settings  # noqa: E402
from app.core.di import get_container  # noqa: E402
from app.main import configure_logging, create_app  # noqa: E402

settings = get_settings()
configure_logging(settings.log_level)
logger = logging.getLogger("ate.vercel")

# Fail the cold start rather than the request. A function that cannot verify content
# must not accept traffic at all.
settings.validate_runtime()

app = create_app()

# Warm the knowledge index while the instance is still initialising. FastAPI's startup
# event does not fire reliably under every serverless adapter, so this is explicit.
_container = get_container()
_stats = _container.knowledge_base.stats()
_container.retrieval.index()
logger.info(
    "Cold start complete — %s dealership(s), %s record(s), adjudicator=%s, storage=%s",
    _stats["clients"],
    _stats["records"],
    _container.llm.name if _container.llm.available else "deterministic-only",
    "postgres" if _container.store.persistent else "in-memory",
)
