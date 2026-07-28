"""Shared test fixtures.

Every test runs against the fictional Aurora / Example Motors knowledge root and a
frozen clock, so date-sensitive rules (expired offers, stale model years) are
deterministic rather than dependent on when the suite happens to run.
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.core.clock import FrozenClock  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.core.di import Container  # noqa: E402

FIXTURE_KNOWLEDGE = BACKEND / "tests" / "fixtures" / "knowledge"
FIXTURE_CONTENT = BACKEND / "tests" / "fixtures" / "content"

#: The review date every test uses. The fixture lease offer expired 2026-06-30, so
#: this date is deliberately after it.
REVIEW_MOMENT = datetime(2026, 7, 28, 12, 0, tzinfo=timezone.utc)
REVIEW_DATE = REVIEW_MOMENT.date()


def build_settings(**overrides) -> Settings:
    defaults = {
        "knowledge_root": FIXTURE_KNOWLEDGE,
        "current_model_year": 2026,
        "verify_min_confidence": 0.70,
        "anthropic_api_key": None,
        "env": "test",
    }
    defaults.update(overrides)
    return Settings(**defaults)


def build_container(**overrides) -> Container:
    """A fully wired container against the fixture world, with no network access."""
    return Container(settings=build_settings(**overrides), clock=FrozenClock(REVIEW_MOMENT))


def sample_article() -> str:
    return (FIXTURE_CONTENT / "vertex-review.md").read_text(encoding="utf-8")


# pytest-style fixtures, used when pytest is available. The stdlib runner in
# scripts/run_tests.py calls the builder functions above directly.
try:  # pragma: no cover - optional dependency
    import pytest

    @pytest.fixture(scope="session")
    def container() -> Container:
        return build_container()

    @pytest.fixture(scope="session")
    def scope(container: Container):
        return container.repository.scope_for("example-motors")

    @pytest.fixture(scope="session")
    def report_bundle(container: Container):
        from app.domain.enums import ContentType, SourceFormat

        result = container.pipeline.run(
            raw=sample_article(),
            dealer_slug="example-motors",
            content_type=ContentType.BLOG_ARTICLE,
            source_format=SourceFormat.MARKDOWN,
        )
        assert result.succeeded, result.run.error
        return result.bundle

except ImportError:  # pragma: no cover
    pass
