"""Built-in console.

Renders server-side HTML, so these tests assert on status codes and the presence of
load-bearing content. They exist mainly to catch the class of bug that shipped once:
a statement-level `+` continuation after a triple-quoted f-string parses as a unary
plus, producing a page that imports cleanly and then 500s at request time.
"""

from __future__ import annotations

import os
import re

from tests.conftest import FIXTURE_KNOWLEDGE, sample_article

ADMIN_EMAIL = "console-admin@example.test"
ADMIN_PASSWORD = "console-test-password-1"


def _client(*, open_console: bool = True):  # noqa: ANN202
    os.environ["ATE_KNOWLEDGE_ROOT"] = str(FIXTURE_KNOWLEDGE)
    os.environ["ATE_BOOTSTRAP_ADMIN_EMAIL"] = ADMIN_EMAIL
    os.environ["ATE_BOOTSTRAP_ADMIN_PASSWORD"] = ADMIN_PASSWORD
    os.environ["ATE_JWT_SECRET"] = "console-test-secret-sufficiently-long-value"
    os.environ["ATE_DATABASE_URL"] = "postgresql+psycopg://invalid:0@127.0.0.1:1/none"
    os.environ["ATE_OPEN_CONSOLE"] = "true" if open_console else "false"

    from app.core.config import get_settings
    from app.core.di import reset_container

    get_settings.cache_clear()
    reset_container()

    from fastapi.testclient import TestClient

    from app.main import create_app

    client = TestClient(create_app(), follow_redirects=False)
    return client


def _signed_in():  # noqa: ANN202
    """A client with the console's default posture: open, no sign-in step."""
    client = _client()
    client.follow_redirects = True
    return client


def _authenticated():  # noqa: ANN202
    """A client that signed in, for the gated posture (`ATE_OPEN_CONSOLE=false`)."""
    client = _client(open_console=False)
    response = client.post(
        "/console/login",
        data={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD, "next": "/"},
    )
    assert response.status_code == 303, response.text
    assert "ate_session" in response.cookies, "Login did not set the session cookie."
    client.follow_redirects = True
    return client


def _verify(client) -> str:  # noqa: ANN001
    """Submit the sample article and return the resulting report id."""
    client.follow_redirects = False
    response = client.post(
        "/console/verify",
        data={
            "dealer_slug": "example-motors",
            "content_type": "BLOG_ARTICLE",
            "title": "2026 Vertex Review",
            "content": sample_article(),
        },
    )
    assert response.status_code == 303, response.text
    location = response.headers["location"]
    client.follow_redirects = True
    return location.rsplit("/", 1)[-1]


# ---------------------------------------------------------------------------


def test_the_dashboard_opens_directly_with_no_sign_in() -> None:
    """The default posture: a URL is all it takes."""
    response = _client().get("/")
    assert response.status_code == 200, "The console asked for a sign-in it should not need."
    assert response.headers["content-type"].startswith("text/html")
    assert "Verification dashboard" in response.text


def test_no_console_page_asks_for_a_sign_in() -> None:
    client = _signed_in()
    report_id = _verify(client)

    for path in ("/", "/reports", "/clients", "/console/admin", f"/reports/{report_id}"):
        response = client.get(path)
        assert response.status_code == 200, f"{path} → {response.status_code}"
        assert "Sign in" not in response.text, f"{path} still shows a sign-in prompt"
        assert "Sign out" not in response.text, f"{path} offers to end a session that has none"


def test_the_login_url_redirects_instead_of_gating() -> None:
    """An old bookmark must not resurrect a screen that no longer applies."""
    response = _client().get("/console/login")
    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_sign_in_still_works_when_it_is_switched_back_on() -> None:
    """`ATE_OPEN_CONSOLE=false` restores the gate intact."""
    client = _client(open_console=False)

    root = client.get("/")
    assert root.status_code == 303
    assert "/console/login" in root.headers["location"]

    form = client.get("/console/login")
    assert form.status_code == 200
    assert "<!doctype html>" in form.text.lower()

    bad = client.post(
        "/console/login", data={"email": ADMIN_EMAIL, "password": "wrong", "next": "/"}
    )
    assert bad.status_code == 303
    assert "error=" in bad.headers["location"]

    assert _authenticated().get("/").status_code == 200


def test_dashboard_renders_for_a_signed_in_user() -> None:
    response = _signed_in().get("/")
    assert response.status_code == 200
    assert "Verification dashboard" in response.text
    assert "Example Motors" in response.text


def test_every_console_page_renders() -> None:
    """The regression guard: each page is actually executed, not merely imported."""
    client = _signed_in()
    report_id = _verify(client)

    pages = [
        "/",
        "/reports",
        "/clients",
        "/clients/example-motors",
        "/console/admin",
        f"/reports/{report_id}",
        f"/reports/{report_id}?tab=findings",
        f"/reports/{report_id}?tab=plan",
    ]
    for path in pages:
        response = client.get(path)
        assert response.status_code == 200, f"{path} returned {response.status_code}"
        assert response.headers["content-type"].startswith("text/html"), path
        assert "</html>" in response.text, f"{path} produced truncated HTML"


def test_report_page_shows_score_verdicts_and_evidence() -> None:
    client = _signed_in()
    report_id = _verify(client)
    html = client.get(f"/reports/{report_id}").text

    assert "Truth Score" in html
    assert "DO NOT PUBLISH" in html
    # Evidence must be quoted verbatim, not summarized.
    assert "knowledge/oem/aurora/specs" in html
    assert "Recommended correction" in html


def test_console_refuses_approval_while_blockers_remain() -> None:
    client = _signed_in()
    report_id = _verify(client)

    client.follow_redirects = False
    assert (
        client.post(
            f"/console/reports/{report_id}/review", data={"to_status": "IN_REVIEW"}
        ).status_code
        == 303
    )
    client.follow_redirects = True

    denied = client.post(
        f"/console/reports/{report_id}/review", data={"to_status": "APPROVED"}
    )
    assert denied.status_code == 409
    assert "unresolved blocking item" in denied.text


def test_console_export_downloads() -> None:
    client = _signed_in()
    report_id = _verify(client)
    response = client.get(f"/console/reports/{report_id}/export?fmt=JSON")
    assert response.status_code == 200
    assert "attachment" in response.headers["content-disposition"]
    assert len(response.content) > 1000


def test_missing_export_dependency_renders_a_readable_error() -> None:
    """A missing optional package must name the package, not leak a stack trace."""
    client = _signed_in()
    report_id = _verify(client)
    response = client.get(f"/console/reports/{report_id}/export?fmt=XLSX")
    if response.status_code == 200:
        return  # openpyxl is installed in this environment
    assert "openpyxl" in response.text
    assert "Traceback" not in response.text


def test_a_gated_console_still_refuses_an_anonymous_report_read() -> None:
    client = _authenticated()
    report_id = _verify(client)

    anonymous = _client(open_console=False)
    anonymous.follow_redirects = False
    response = anonymous.get(f"/reports/{report_id}")
    assert response.status_code == 303
    assert "/console/login" in response.headers["location"]


def test_the_json_api_still_requires_a_token() -> None:
    """Opening the console must not open the API. Different surface, different rule."""
    client = _client()
    for path in ("/api/v1/reports", "/api/v1/clients"):
        response = client.get(path)
        assert response.status_code == 401, f"{path} → {response.status_code}, expected 401"


def test_html_is_escaped_against_injection() -> None:
    """Content under review is untrusted input and is rendered, so it must be escaped."""
    client = _signed_in()
    client.follow_redirects = False
    response = client.post(
        "/console/verify",
        data={
            "dealer_slug": "example-motors",
            "content_type": "BLOG_ARTICLE",
            "title": "<script>alert('xss')</script>",
            "content": "The 2026 Aurora Vertex Base produces <img src=x onerror=alert(1)> 201 horsepower.",
        },
    )
    assert response.status_code == 303
    client.follow_redirects = True
    html = client.get(response.headers["location"]).text

    # The payloads must survive as inert text, not as markup. Asserting on the raw
    # tag opener is the meaningful check: escaping leaves the attribute substring
    # ("onerror=alert(1)") intact and harmless, so testing for that would fail on
    # correctly-escaped output.
    assert "<script>alert" not in html, "Script tag rendered unescaped."
    assert "<img src=x" not in html, "Image tag rendered unescaped."
    assert "&lt;script&gt;" in html, "Title payload was not echoed back escaped."
    assert "&lt;img" in html, "Content payload was not echoed back escaped."
