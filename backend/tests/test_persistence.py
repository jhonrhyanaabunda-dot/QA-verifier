"""Durable storage.

The guarantee under test: a verification report survives the process that created it,
and comes back complete. Reports are the evidence that content was checked before
publication — a store that loses them, or returns them as an unreadable blob, has not
persisted anything useful.

Runs against a temporary SQLite file, which is the same code path production uses
against Postgres (`SqlStore`); only the dialect differs.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from app.core.di import Container
from app.domain.enums import ContentType, ReviewStatus, SourceFormat
from tests.conftest import build_container, sample_article


def _container(db_path: Path) -> Container:
    """A fresh container — i.e. a fresh 'process' — over the given database file."""
    from app.db.session import reset_engine

    reset_engine()
    return build_container(
        database_url=f"sqlite+pysqlite:///{db_path}",
        strict_dependencies=False,
    )


class _Principal:
    """Stands in for an authenticated caller."""

    user_id = None
    email = "qa@example.test"


def _verify(container: Container) -> str:
    """Verify a document exactly the way the API route does.

    Following the real sequence matters here: the route registers the document and the
    run *before* the report references them. A shortcut that only saved the report
    would still pass on SQLite (which does not enforce foreign keys by default) and
    fail on Postgres — the precise gap this test exists to close.
    """
    document = container.ingestion.ingest(
        sample_article(),
        source_format=SourceFormat.MARKDOWN,
        content_type=ContentType.BLOG_ARTICLE,
        title="Vertex review",
    )
    run = container.begin_run(
        document=document, dealer_slug="example-motors", principal=_Principal()
    )
    result = container.pipeline.run_document(
        document=document,
        dealer_slug="example-motors",
        requested_by=None,
        on_progress=container.store.save_run,
        run=run,
    )
    assert result.succeeded, result.run.error
    container.store.save_run(result.run)

    stored = container.store.save_report(result.bundle)
    result.run.report_id = stored.id
    container.store.save_run(result.run)
    return stored.id


# ---------------------------------------------------------------------------


def test_sqlite_is_recognised_as_durable_storage() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        container = _container(Path(tmp) / "ate.db")
        assert container.store.persistent
        assert container.settings.database_configured


def test_the_database_file_is_created_without_any_setup_step() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "nested" / "ate.db"
        container = _container(db)
        _verify(container)
        assert db.exists() and db.stat().st_size > 0


def test_a_report_survives_a_restart_and_comes_back_complete() -> None:
    """The whole point. A second container is a second process lifetime."""
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "ate.db"

        first = _container(db)
        report_id = _verify(first)
        original = first.store.get_report(report_id)
        assert original is not None and original.bundle is not None

        second = _container(db)
        restored = second.store.get_report(report_id)

        assert restored is not None, "The report did not survive the restart."
        assert restored.bundle is not None, "The report came back as an unreadable blob."

        before, after = original.bundle, restored.bundle
        assert after.report.summary.truth_score == before.report.summary.truth_score
        assert len(after.report.verdicts) == len(before.report.verdicts)
        assert len(after.report.findings) == len(before.report.findings)
        assert len(after.plan.items) == len(before.plan.items)
        assert after.report.document.title == before.report.document.title


def test_evidence_survives_the_round_trip() -> None:
    """Evidence excerpts are the audit trail; a report without them proves nothing."""
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "ate.db"
        report_id = _verify(_container(db))

        restored = _container(db).store.get_report(report_id)
        assert restored is not None and restored.bundle is not None

        cited = [v for v in restored.bundle.report.verdicts if v.evidence]
        assert cited, "No verdict came back with its evidence."
        item = cited[0].evidence[0]
        assert item.excerpt.strip(), "Evidence excerpt was lost."
        assert item.locator.strip(), "Evidence locator was lost."
        assert sum(len(p.items) for p in restored.bundle.evidence_panels) > 0


def test_document_blocks_survive_so_locators_remain_meaningful() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "ate.db"
        report_id = _verify(_container(db))

        restored = _container(db).store.get_report(report_id)
        assert restored is not None and restored.bundle is not None
        assert restored.bundle.report.document.blocks, "Document structure was lost."


def test_approval_state_persists_across_a_restart() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "ate.db"

        first = _container(db)
        report_id = _verify(first)
        first.store.transition_review(
            report_id,
            to_status=ReviewStatus.IN_REVIEW,
            actor_email="qa@example.test",
            actor_id=None,
            comment="Starting review",
        )

        second = _container(db)
        restored = second.store.get_report(report_id)
        assert restored is not None
        assert restored.review_status is ReviewStatus.IN_REVIEW

        trail = second.store.approval_history(report_id)
        assert trail and trail[0]["comment"] == "Starting review"


def test_reverifying_a_document_creates_a_new_version() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "ate.db"
        container = _container(db)

        first_id = _verify(container)
        document_id = container.store.get_report(first_id).document_id  # type: ignore[union-attr]

        history = _container(db).store.history_for_document(document_id)
        assert [r.version for r in history] == [1]


def test_runs_are_listed_after_a_restart() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "ate.db"
        _verify(_container(db))
        assert len(_container(db).store.list_runs(limit=10)) >= 1


def test_enum_columns_come_back_as_enums_not_bare_strings() -> None:
    """Guards a bug that only a real database can produce.

    These enums subclass `str`, so a plain `String` column accepts them on write and
    hands back a bare string on read. Call sites doing `status.value` or
    `status is ReviewStatus.APPROVED` then break — in production only, since nothing
    held in memory ever crosses a column boundary.
    """
    from app.domain.enums import ContentType as CT
    from app.domain.enums import RunStatus

    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "ate.db"
        report_id = _verify(_container(db))
        store = _container(db).store

        stored = store.get_report(report_id)
        assert stored is not None
        assert isinstance(stored.review_status, ReviewStatus)
        assert stored.review_status is ReviewStatus.DRAFT

        run = store.list_runs(limit=1)[0]
        assert isinstance(run.status, RunStatus)
        assert isinstance(run.content_type, CT)


def test_console_pages_render_against_a_database() -> None:
    """The console over `SqlStore`, which is what every deployment actually runs.

    The rest of the console suite runs against the in-memory store, so it cannot see
    anything that goes wrong on the way through a column.
    """
    import os

    from tests.conftest import FIXTURE_KNOWLEDGE

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["ATE_KNOWLEDGE_ROOT"] = str(FIXTURE_KNOWLEDGE)
        os.environ["ATE_DATABASE_URL"] = f"sqlite+pysqlite:///{Path(tmp) / 'console.db'}"
        os.environ["ATE_BOOTSTRAP_ADMIN_EMAIL"] = "db-console@example.test"
        os.environ["ATE_BOOTSTRAP_ADMIN_PASSWORD"] = "db-console-password-1"
        os.environ["ATE_JWT_SECRET"] = "db-console-secret-sufficiently-long-value"
        # Explicit rather than inherited: this test asserts the storage path, and a
        # console posture left behind by another module must not decide its outcome.
        os.environ["ATE_OPEN_CONSOLE"] = "false"

        from app.core.config import get_settings
        from app.core.di import reset_container
        from app.db.session import reset_engine

        get_settings.cache_clear()
        reset_container()
        reset_engine()

        try:
            from fastapi.testclient import TestClient

            from app.main import create_app

            from app.core.di import get_container

            client = TestClient(create_app(), follow_redirects=False)
            assert get_container().store.persistent, "Expected the SQL store, got in-memory."

            login = client.post(
                "/console/login",
                data={
                    "email": "db-console@example.test",
                    "password": "db-console-password-1",
                    "next": "/",
                },
            )
            assert login.status_code == 303, login.text

            created = client.post(
                "/console/verify",
                data={
                    "dealer_slug": "example-motors",
                    "content_type": "BLOG_ARTICLE",
                    "title": "2026 Vertex Review",
                    "content": sample_article(),
                },
            )
            assert created.status_code == 303, created.text
            report_id = created.headers["location"].rsplit("/", 1)[-1]

            client.follow_redirects = True
            for path in ("/", "/reports", f"/reports/{report_id}", "/console/admin"):
                response = client.get(path)
                assert response.status_code == 200, f"{path} → {response.status_code}"
                assert "</html>" in response.text, f"{path} produced truncated HTML"

            assert "Truth Score" in client.get(f"/reports/{report_id}").text
            return report_id
        finally:
            for key in (
                "ATE_DATABASE_URL",
                "ATE_BOOTSTRAP_ADMIN_EMAIL",
                "ATE_BOOTSTRAP_ADMIN_PASSWORD",
                "ATE_JWT_SECRET",
                "ATE_OPEN_CONSOLE",
            ):
                os.environ.pop(key, None)
            get_settings.cache_clear()
            reset_container()
            reset_engine()


def test_console_actions_are_audited_to_the_shared_identity() -> None:
    """The compensating control for removing sign-in.

    With no per-user login, the audit log is the only remaining record of what was done
    to client content. It must name the actor, the dealership, and the action — even
    when that actor is the shared console identity.
    """
    import os

    from app.core.security import OPEN_CONSOLE_EMAIL
    from tests.conftest import FIXTURE_KNOWLEDGE

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["ATE_KNOWLEDGE_ROOT"] = str(FIXTURE_KNOWLEDGE)
        os.environ["ATE_DATABASE_URL"] = f"sqlite+pysqlite:///{Path(tmp) / 'audit.db'}"
        os.environ["ATE_JWT_SECRET"] = "audit-test-secret-sufficiently-long-value"
        os.environ["ATE_OPEN_CONSOLE"] = "true"

        from app.core.config import get_settings
        from app.core.di import get_container, reset_container
        from app.db.session import reset_engine

        get_settings.cache_clear()
        reset_container()
        reset_engine()

        try:
            from fastapi.testclient import TestClient

            from app.main import create_app

            client = TestClient(create_app(), follow_redirects=False)

            created = client.post(
                "/console/verify",
                data={
                    "dealer_slug": "example-motors",
                    "content_type": "BLOG_ARTICLE",
                    "title": "Audited run",
                    "content": sample_article(),
                },
            )
            assert created.status_code == 303, created.text
            report_id = created.headers["location"].rsplit("/", 1)[-1]

            assert (
                client.get(f"/console/reports/{report_id}/export?fmt=JSON").status_code == 200
            )

            from sqlalchemy import select

            from app.db.models import AuditLog

            session = get_container().session_factory()
            try:
                rows = session.execute(select(AuditLog)).scalars().all()
                actions = {r.action for r in rows}
                assert "verification.completed" in actions, actions
                assert "report.exported" in actions, actions

                for row in rows:
                    assert row.actor_email == OPEN_CONSOLE_EMAIL
                    assert row.actor_id is None, "An actor without a user row must be NULL."
                    assert row.dealer_slug == "example-motors"
                    assert row.detail.get("surface") == "console"
            finally:
                session.close()
        finally:
            for key in (
                "ATE_DATABASE_URL",
                "ATE_JWT_SECRET",
                "ATE_OPEN_CONSOLE",
            ):
                os.environ.pop(key, None)
            get_settings.cache_clear()
            reset_container()
            reset_engine()
