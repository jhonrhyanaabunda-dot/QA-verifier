"""API integration tests.

Exercised through FastAPI's TestClient against the fixture knowledge base, with no
database and no LLM — the same degraded configuration the platform must survive.
"""

from __future__ import annotations

import os
import time
from typing import Any

from tests.conftest import FIXTURE_KNOWLEDGE, sample_article

ADMIN_EMAIL = "qa-admin@example.test"
ADMIN_PASSWORD = "correct-horse-battery-staple"


def _client():  # noqa: ANN202
    os.environ["ATE_KNOWLEDGE_ROOT"] = str(FIXTURE_KNOWLEDGE)
    os.environ["ATE_BOOTSTRAP_ADMIN_EMAIL"] = ADMIN_EMAIL
    os.environ["ATE_BOOTSTRAP_ADMIN_PASSWORD"] = ADMIN_PASSWORD
    os.environ["ATE_JWT_SECRET"] = "test-secret-value-that-is-sufficiently-long"
    os.environ["ATE_DATABASE_URL"] = "postgresql+psycopg://invalid:0@127.0.0.1:1/none"

    from app.core.config import get_settings
    from app.core.di import reset_container

    get_settings.cache_clear()
    reset_container()

    from fastapi.testclient import TestClient

    from app.main import create_app

    return TestClient(create_app())


def _auth(client) -> dict[str, str]:  # noqa: ANN001
    response = client.post(
        "/api/v1/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


# ---------------------------------------------------------------------------


def test_health_and_readiness() -> None:
    client = _client()
    assert client.get("/health").json()["status"] == "ok"
    ready = client.get("/ready").json()
    assert ready["status"] == "ready", ready
    assert ready["knowledge_records"] > 0


def test_unauthenticated_requests_are_rejected() -> None:
    client = _client()
    response = client.get("/api/v1/clients")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "authentication_failed"


def test_login_and_identity() -> None:
    client = _client()
    headers = _auth(client)
    me = client.get("/api/v1/auth/me", headers=headers).json()
    assert me["email"] == ADMIN_EMAIL
    assert me["role"] == "ADMIN"
    assert "review:approve" in me["permissions"]


def test_bad_credentials_do_not_leak_account_existence() -> None:
    client = _client()
    unknown = client.post(
        "/api/v1/auth/login", json={"email": "nobody@example.test", "password": "whatever1234"}
    )
    wrong = client.post(
        "/api/v1/auth/login", json={"email": ADMIN_EMAIL, "password": "wrong-password-here"}
    )
    assert unknown.status_code == wrong.status_code == 401
    assert unknown.json()["error"]["message"] == wrong.json()["error"]["message"]


def test_client_listing_and_detail() -> None:
    client = _client()
    headers = _auth(client)

    listing = client.get("/api/v1/clients", headers=headers).json()
    assert any(c["slug"] == "example-motors" for c in listing)

    detail = client.get("/api/v1/clients/example-motors", headers=headers).json()
    assert detail["brand"] == "Aurora"
    assert detail["record_count"] > 0
    assert detail["lease_offer_count"] == 1


def test_unknown_dealer_returns_a_typed_error() -> None:
    client = _client()
    headers = _auth(client)
    response = client.get("/api/v1/clients/does-not-exist", headers=headers)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "dealer_not_found"


def test_full_verification_flow_through_the_api() -> None:
    client = _client()
    headers = _auth(client)

    started = client.post(
        "/api/v1/verification/text",
        headers=headers,
        json={
            "dealer_slug": "example-motors",
            "content": sample_article(),
            "content_type": "BLOG_ARTICLE",
            "source_format": "MARKDOWN",
            "title": "2026 Aurora Vertex Review",
        },
    )
    # Verification runs inline, so the response already carries a terminal state.
    # This is the contract serverless platforms require: nothing continues after the
    # response is returned.
    assert started.status_code == 200, started.text
    completed = started.json()
    assert completed["status"] == "COMPLETED", completed
    assert completed["duration_seconds"] is not None
    report_id = completed["report_id"]
    assert report_id

    # The run remains queryable for history and for clients that poll.
    run = client.get(f"/api/v1/verification/runs/{report_id and completed['id']}", headers=headers)
    assert run.status_code == 200
    assert run.json()["status"] == "COMPLETED"

    report = client.get(f"/api/v1/reports/{report_id}", headers=headers).json()
    assert report["summary"]["total_claims"] > 10
    assert report["summary"]["truth_score"] < 60
    assert report["blocking_count"] > 0
    assert report["verdicts"], "The report carried no verdicts."
    assert report["findings"], "The report carried no findings."

    # Every verdict must carry reasoning; a bare pass/fail is not acceptable output.
    for verdict in report["verdicts"]:
        assert len(verdict["explanation"]) >= 20, verdict


def _wait_for_run(client, headers, run_id: str, attempts: int = 40) -> dict[str, Any]:  # noqa: ANN001
    for _ in range(attempts):
        run = client.get(f"/api/v1/verification/runs/{run_id}", headers=headers).json()
        if run["status"] in ("COMPLETED", "FAILED"):
            return run
        time.sleep(0.05)
    raise AssertionError(f"Run {run_id} did not finish in time.")


def test_approval_is_blocked_while_critical_items_remain() -> None:
    """The workflow must refuse to approve content that still has blockers."""
    client = _client()
    headers = _auth(client)

    started = client.post(
        "/api/v1/verification/text",
        headers=headers,
        json={
            "dealer_slug": "example-motors",
            "content": sample_article(),
            "content_type": "BLOG_ARTICLE",
            "source_format": "MARKDOWN",
        },
    )
    report_id = started.json()["report_id"]

    moved = client.post(
        f"/api/v1/reports/{report_id}/review",
        headers=headers,
        json={"to_status": "IN_REVIEW", "comment": "Starting review"},
    )
    assert moved.status_code == 200, moved.text

    approved = client.post(
        f"/api/v1/reports/{report_id}/review",
        headers=headers,
        json={"to_status": "APPROVED", "comment": "Looks fine to me"},
    )
    assert approved.status_code == 409, approved.text
    assert "blocking" in approved.json()["error"]["message"].lower()


def test_illegal_workflow_transition_is_rejected() -> None:
    client = _client()
    headers = _auth(client)
    started = client.post(
        "/api/v1/verification/text",
        headers=headers,
        json={
            "dealer_slug": "example-motors",
            "content": "The 2026 Aurora Vertex Base produces 201 horsepower.",
            "content_type": "BLOG_ARTICLE",
        },
    )
    response = client.post(
        f"/api/v1/reports/{started.json()['report_id']}/review",
        headers=headers,
        json={"to_status": "PUBLISHED"},
    )
    assert response.status_code == 409
    assert "allowed" in response.json()["error"]["details"]


def test_export_returns_a_downloadable_artifact() -> None:
    client = _client()
    headers = _auth(client)
    started = client.post(
        "/api/v1/verification/text",
        headers=headers,
        json={
            "dealer_slug": "example-motors",
            "content": sample_article(),
            "content_type": "BLOG_ARTICLE",
            "source_format": "MARKDOWN",
        },
    )
    export = client.post(
        f"/api/v1/reports/{started.json()['report_id']}/export",
        headers=headers,
        json={"format": "JSON"},
    )
    assert export.status_code == 200
    assert "attachment" in export.headers["content-disposition"]
    assert len(export.content) > 1000


def test_admin_health_reports_degraded_dependencies_honestly() -> None:
    client = _client()
    headers = _auth(client)
    health = client.get("/api/v1/admin/health", headers=headers).json()
    assert health["llm"]["primary_available"] is False, "LLM should be reported as unavailable."
    assert health["storage_persistent"] is False, "Storage should be reported as ephemeral."
    assert health["knowledge"]["records"] > 0


def test_viewer_cannot_run_verification() -> None:
    client = _client()
    headers = _auth(client)

    created = client.post(
        "/api/v1/admin/users",
        headers=headers,
        json={
            "email": "viewer@example.test",
            "password": "a-sufficiently-long-password",
            "role": "VIEWER",
        },
    )
    assert created.status_code == 201, created.text

    viewer = client.post(
        "/api/v1/auth/login",
        json={"email": "viewer@example.test", "password": "a-sufficiently-long-password"},
    ).json()
    viewer_headers = {"Authorization": f"Bearer {viewer['access_token']}"}

    denied = client.post(
        "/api/v1/verification/text",
        headers=viewer_headers,
        json={"dealer_slug": "example-motors", "content": "Some content with 201 horsepower."},
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "not_authorized"


def test_dealer_scoped_account_cannot_reach_another_dealership() -> None:
    client = _client()
    headers = _auth(client)

    client.post(
        "/api/v1/admin/users",
        headers=headers,
        json={
            "email": "scoped@example.test",
            "password": "another-long-password-x",
            "role": "EDITOR",
            "dealer_scopes": ["some-other-dealer"],
        },
    )
    scoped = client.post(
        "/api/v1/auth/login",
        json={"email": "scoped@example.test", "password": "another-long-password-x"},
    ).json()
    scoped_headers = {"Authorization": f"Bearer {scoped['access_token']}"}

    denied = client.get("/api/v1/clients/example-motors", headers=scoped_headers)
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "not_authorized"
