"""Built-in review console.

Server-rendered HTML served by the same process as the API, so the platform is usable
in a browser without a Node toolchain. The Next.js dashboard in `frontend/` remains the
production UI; this is the zero-dependency path for local work, locked-down machines,
and demos.

It calls the container directly rather than looping back through HTTP — fewer moving
parts, and no self-request deadlock when the server runs single-worker.

**Access.** By default (`ATE_OPEN_CONSOLE`) the console opens directly, with no sign-in
step: it runs as one shared full-access identity, so a URL is all anyone needs. Nothing
downstream is weakened by this — permissions, dealership scoping, and audit attribution
all evaluate a real `Principal` either way, and the JSON API still requires a bearer
token. What changes is only who that principal is, so this suits a laptop, a demo, or a
network-restricted host, and not a public URL where it would make client content public.

Set `ATE_OPEN_CONSOLE=false` to restore the sign-in screen. It reuses the API's
`TokenService`, storing the JWT in an `HttpOnly` cookie — one identity system, not two.
A session cookie always takes precedence over the shared identity, so turning the
setting on or off never invalidates anyone's session.
"""

from __future__ import annotations

import logging
from typing import Annotated, Optional

from fastapi import APIRouter, Cookie, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.core.di import Container, get_container
from app.core.errors import ATEError, AuthenticationError
from app.core.security import OPEN_CONSOLE_EMAIL, Permission, Principal, console_principal
from app.domain.enums import ContentType, ExportFormat, ReviewStatus, SourceFormat
from app.modules.audit.service import AuditAction
from app.web.layout import (
    CURRENT,
    SEVERITY_CLASS,
    STATUS_CLASS,
    badge,
    empty,
    esc,
    page,
    stats_grid,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["console"], include_in_schema=False)

COOKIE = "ate_session"


# ---------------------------------------------------------------------------
# Session
# ---------------------------------------------------------------------------


def _principal(container: Container, token: Optional[str]) -> Optional[Principal]:
    """Resolve the caller, or `None` when the console requires a sign-in and has none.

    With `ATE_OPEN_CONSOLE` on (the default), there is no sign-in step: the console
    resolves to a single full-access identity and every page opens directly. That is a
    real `Principal`, not a bypass — permission checks, dealership scoping, and audit
    attribution all run exactly as they do for a signed-in user.

    A valid session cookie still wins when one is present, so switching
    `ATE_OPEN_CONSOLE` off does not invalidate anyone's existing session.
    """
    if token:
        try:
            return container.tokens.principal_from_token(token)
        except AuthenticationError:
            pass  # expired or tampered — fall through rather than trapping the user
    if container.settings.open_console:
        return console_principal()
    return None


def _account_label(principal: Principal) -> Optional[str]:
    """The header's account slot — empty for the shared open-console identity.

    `console@local` is an implementation detail of running without sign-in, not a
    person. Showing it, next to a "Sign out" button that ends nothing, would invite
    the reader to trust an attribution the system cannot make.
    """
    return None if principal.email == OPEN_CONSOLE_EMAIL else principal.email


def _client_ip(request: Request) -> Optional[str]:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


def _login_redirect(next_path: str = "/") -> RedirectResponse:
    return RedirectResponse(f"/console/login?next={next_path}", status_code=303)


# ---------------------------------------------------------------------------
# Auth views
# ---------------------------------------------------------------------------


@router.get("/console/login", response_class=HTMLResponse)
def login_form(request: Request, error: str = "", next: str = "/") -> Response:
    # With no sign-in step configured, this URL is a leftover bookmark, not a gate.
    if get_container().settings.open_console:
        return RedirectResponse(next or "/", status_code=303)

    body = f"""
    <div style="max-width:420px;margin:48px auto">
      <h1>Sign in</h1>
      <p class="sub">Automotive Truth Engine review console.</p>
      {f'<div class="err">{esc(error)}</div>' if error else ''}
      <form method="post" action="/console/login" class="card">
        <input type="hidden" name="next" value="{esc(next)}">
        <label for="email">Email</label>
        <input id="email" name="email" type="email" autocomplete="username" required autofocus>
        <label for="password">Password</label>
        <input id="password" name="password" type="password" autocomplete="current-password" required>
        <div style="margin-top:18px"><button type="submit">Sign in</button></div>
      </form>
      <p class="small">
        On first run the API creates a bootstrap administrator and writes its generated
        password to the application log once. There is no default credential.
      </p>
    </div>"""
    return HTMLResponse(page("Sign in", body))


@router.post("/console/login")
def login_submit(
    email: Annotated[str, Form()],
    password: Annotated[str, Form()],
    next: Annotated[str, Form()] = "/",
) -> Response:
    container = get_container()
    try:
        principal = container.users.authenticate(email, password)
    except AuthenticationError as exc:
        return RedirectResponse(
            f"/console/login?error={esc(exc.message)}&next={next}", status_code=303
        )

    token = container.tokens.issue_access_token(principal)
    response = RedirectResponse(next or "/", status_code=303)
    response.set_cookie(
        COOKIE,
        token,
        httponly=True,          # not readable from JavaScript
        samesite="lax",         # survives top-level navigation, blocks cross-site POST
        max_age=container.settings.access_token_ttl_minutes * 60,
        path="/",
    )
    return response


@router.get("/console/logout")
def logout() -> Response:
    """Clear the session cookie.

    Still meaningful with an open console — it drops a signed-in identity and returns
    to the shared one — so the cookie is cleared either way; only the destination
    differs.
    """
    open_console = get_container().settings.open_console
    response = RedirectResponse("/" if open_console else "/console/login", status_code=303)
    response.delete_cookie(COOKIE, path="/")
    return response


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------


@router.get("/", response_class=HTMLResponse)
def dashboard(session: Annotated[Optional[str], Cookie(alias=COOKIE)] = None) -> Response:
    container = get_container()
    principal = _principal(container, session)
    if principal is None:
        return _login_redirect("/")

    dealers = [
        d for d in container.repository.list_dealers() if principal.can_access_dealer(d.slug)
    ]
    reports = [
        r
        for r in container.store.list_reports(limit=8)
        if principal.can_access_dealer(r.dealer_slug)
    ]

    options = "".join(
        f'<option value="{esc(d.slug)}">{esc(d.name)} — {esc(d.brand)}</option>' for d in dealers
    )
    content_types = "".join(
        f'<option value="{c.value}"{" selected" if c is ContentType.BLOG_ARTICLE else ""}>'
        f"{esc(c.value.replace('_', ' ').title())}</option>"
        for c in ContentType
    )

    recent = (
        empty("No verification runs yet. Submit content to produce the first report.")
        if not reports
        else "<table><thead><tr><th>Score</th><th>Document</th><th>Dealership</th>"
        "<th>Status</th></tr></thead><tbody>"
        + "".join(
            f'<tr class="row" onclick="location.href=\'/reports/{esc(r.id)}\'" style="cursor:pointer">'
            f'<td class="num {_score_class(r.truth_score)}">{r.truth_score:.0f}</td>'
            f'<td><a href="/reports/{esc(r.id)}">{esc(r.title)}</a>'
            f'<div class="small">v{r.version} · {esc(r.created_at.strftime("%d %b %H:%M"))}</div></td>'
            f"<td>{esc(r.dealer_slug)}</td>"
            f"<td>{badge(r.review_status.value.replace('_', ' ').title())}</td></tr>"
            for r in reports
        )
        + "</tbody></table>"
    )

    gaps = [d for d in dealers if not d.is_populated]
    gaps_card = (
        ""
        if not gaps
        else f"""
      <div class="card">
        <h3>Knowledge-base intake gaps</h3>
        <p class="small">{len(gaps)} dealership{"" if len(gaps) == 1 else "s"} have incomplete
        intake. Their dealer-level claims correctly resolve to <em>Unsupported</em> —
        the engine reports the gap rather than guessing a value.</p>
        <ul class="plain">"""
        + "".join(
            f'<li><a href="/clients/{esc(d.slug)}">{esc(d.name)}</a> '
            f'<span class="small">— {len(d.intake_gaps)} gaps</span></li>'
            for d in gaps[:8]
        )
        + "</ul></div>"
    )

    body = f"""
    <h1>Verification dashboard</h1>
    <p class="sub">Submit content for pre-publication verification against the client
    knowledge base and OEM specifications.</p>
    <div class="grid two">
      <div>
        <div class="card">
          <h3>Verify content</h3>
          <form method="post" action="/console/verify" enctype="multipart/form-data">
            <label for="dealer">Dealership</label>
            <select id="dealer" name="dealer_slug" required>{options}</select>
            <label for="ctype">Content type</label>
            <select id="ctype" name="content_type">{content_types}</select>
            <label for="title">Title (optional)</label>
            <input id="title" name="title" placeholder="2026 Camry Research Page">
            <label for="content">Paste content</label>
            <textarea id="content" name="content"
              placeholder="Paste plain text, Markdown, or HTML…"></textarea>
            <label for="file">…or upload a file</label>
            <input id="file" name="file" type="file" accept=".txt,.md,.html,.htm,.pdf,.docx">
            <p class="small">Text, Markdown, HTML, PDF, or DOCX. Headings, tables and lists
            are preserved so every claim keeps a precise location.</p>
            <div style="margin-top:16px"><button type="submit">Run verification</button></div>
          </form>
        </div>
      </div>
      <div>
        <div class="card"><h3>Recent reports</h3>{recent}</div>
        {gaps_card}
      </div>
    </div>"""
    return HTMLResponse(
        page("Dashboard", body, active="/", user_email=_account_label(principal),
             environment=_environment_label(container))
    )


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------


@router.post("/console/verify")
async def verify(
    request: Request,
    dealer_slug: Annotated[str, Form()],
    content_type: Annotated[str, Form()] = "OTHER",
    title: Annotated[str, Form()] = "",
    content: Annotated[str, Form()] = "",
    file: Optional[UploadFile] = None,
    session: Annotated[Optional[str], Cookie(alias=COOKIE)] = None,
) -> Response:
    container = get_container()
    principal = _principal(container, session)
    if principal is None:
        return _login_redirect("/")

    try:
        principal.require(Permission.VERIFICATION_RUN)
        principal.require_dealer(dealer_slug)

        raw: object = content
        filename = None
        if file is not None and file.filename:
            raw = await file.read()
            filename = file.filename
        if not raw:
            raise ATEError("Paste some content or choose a file to verify.")

        document = container.ingestion.ingest(
            raw,  # type: ignore[arg-type]
            filename=filename,
            content_type=ContentType(content_type),
            title=title or None,
        )
        run = container.begin_run(
            document=document, dealer_slug=dealer_slug, principal=principal
        )

        # Run inline. Without an LLM this completes in milliseconds; with one it takes
        # longer, which is why the result page polls rather than the browser blocking.
        result = container.pipeline.run_document(
            document=document,
            dealer_slug=dealer_slug,
            requested_by=principal.user_id,
            run=run,
        )
        container.store.save_run(result.run)
        if result.succeeded and result.bundle is not None:
            stored = container.store.save_report(result.bundle)
            result.run.report_id = stored.id
            container.store.save_run(result.run)
            container.audit.record(
                action=AuditAction.VERIFICATION_COMPLETED,
                principal=principal,
                resource_type="report",
                resource_id=stored.id,
                dealer_slug=dealer_slug,
                detail={
                    "truth_score": stored.truth_score,
                    "claims": result.bundle.report.summary.total_claims,
                    "blocking": result.bundle.plan.blocking_count,
                    "surface": "console",
                },
                ip_address=_client_ip(request),
            )
            return RedirectResponse(f"/reports/{stored.id}", status_code=303)

        container.audit.record(
            action=AuditAction.VERIFICATION_FAILED,
            principal=principal,
            resource_type="run",
            resource_id=result.run.id,
            dealer_slug=dealer_slug,
            outcome="error",
            detail={"error": result.run.error, "surface": "console"},
            ip_address=_client_ip(request),
        )

        return HTMLResponse(
            page(
                "Verification failed",
                f'<h1>Verification failed</h1><div class="err">{esc(result.run.error)}</div>'
                '<p><a class="btn ghost" href="/">Back to dashboard</a></p>',
                user_email=_account_label(principal),
            ),
            status_code=500,
        )

    except ATEError as exc:
        return HTMLResponse(
            page(
                "Verification failed",
                f'<h1>Could not verify</h1><div class="err">{esc(exc.message)}</div>'
                '<p><a class="btn ghost" href="/">Back to dashboard</a></p>',
                user_email=_account_label(principal),
            ),
            status_code=exc.http_status,
        )


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------


@router.get("/reports", response_class=HTMLResponse)
def report_list(
    q: str = "",
    session: Annotated[Optional[str], Cookie(alias=COOKIE)] = None,
) -> Response:
    container = get_container()
    principal = _principal(container, session)
    if principal is None:
        return _login_redirect("/reports")

    reports = [
        r
        for r in container.store.list_reports(query=q or None, limit=100)
        if principal.can_access_dealer(r.dealer_slug)
    ]

    table = (
        empty("No reports match.")
        if not reports
        else "<table><thead><tr><th>Score</th><th>Document</th><th>Dealership</th>"
        "<th>Version</th><th>Status</th><th>Generated</th></tr></thead><tbody>"
        + "".join(
            f'<tr class="row"><td class="num {_score_class(r.truth_score)}">{r.truth_score:.0f}</td>'
            f'<td><a href="/reports/{esc(r.id)}">{esc(r.title)}</a></td>'
            f"<td>{esc(r.dealer_slug)}</td><td>v{r.version}</td>"
            f"<td>{badge(r.review_status.value.replace('_', ' ').title())}</td>"
            f'<td class="small">{esc(r.created_at.strftime("%d %b %Y %H:%M"))}</td></tr>'
            for r in reports
        )
        + "</tbody></table>"
    )

    body = f"""
    <h1>Reports</h1>
    <p class="sub">Every verification run, searchable by document title.</p>
    <form method="get" action="/reports" class="card" style="display:flex;gap:10px;align-items:flex-end">
      <div style="flex:1"><label for="q">Search</label>
        <input id="q" name="q" value="{esc(q)}" placeholder="Document title…"></div>
      <button type="submit">Search</button>
    </form>
    <div class="card">{table}</div>"""
    return HTMLResponse(page("Reports", body, active="/reports", user_email=_account_label(principal),
             environment=_environment_label(container)))


@router.get("/reports/{report_id}", response_class=HTMLResponse)
def report_detail(
    report_id: str,
    tab: str = "claims",
    session: Annotated[Optional[str], Cookie(alias=COOKIE)] = None,
) -> Response:
    container = get_container()
    principal = _principal(container, session)
    if principal is None:
        return _login_redirect(f"/reports/{report_id}")

    stored = container.store.get_report(report_id)
    if stored is None or stored.bundle is None:
        return HTMLResponse(
            page("Not found", '<h1>Report not found</h1><p class="sub">It may have been lost '
                 "when the server restarted — this deployment has no database.</p>",
                 user_email=_account_label(principal)),
            status_code=404,
        )
    if not principal.can_access_dealer(stored.dealer_slug):
        return HTMLResponse(page("Not authorized", "<h1>Not authorized</h1>"), status_code=403)

    bundle = stored.bundle
    report = bundle.report
    summary = report.summary
    panels = {p.verdict_id: p for p in bundle.evidence_panels}

    score_kind = _score_class(summary.truth_score)
    header = f"""
    <h1>{esc(report.document.title or 'Untitled')}</h1>
    <p class="sub">{esc(report.scope.dealer_name)} · {esc(report.scope.brand)} ·
      {esc(report.document.content_type.value.replace('_', ' ').title())} ·
      {esc(report.generated_at.strftime('%d %b %Y %H:%M'))} ·
      {badge(report.review_status.value.replace('_', ' ').title())}</p>

    <div class="card">
      <div class="score">
        <div><div class="num {score_kind}">{summary.truth_score:.1f}</div>
          <div class="small">Truth Score / 100</div></div>
        <div class="rec"><strong>{esc(summary.publication_recommendation)}</strong></div>
      </div>
      {stats_grid([
        ("Claims", summary.total_claims, ""),
        ("Verified", summary.verified_claims, "ok"),
        ("False", summary.false_claims, "bad"),
        ("Unsupported", summary.unsupported_claims, "warn"),
        ("Outdated", summary.outdated_claims, "orange"),
        ("Needs review", summary.needs_human_review_claims, "info"),
        ("Contradictions", summary.contradictions, ""),
        ("Hallucinations", summary.hallucinations, "bad"),
        ("Critical", summary.critical_errors, "bad"),
        ("Blockers", bundle.plan.blocking_count, "bad"),
      ])}
    </div>"""

    caveat = (
        f'<div class="note"><strong>Coverage caveats.</strong><ul class="plain">'
        + "".join(f"<li>· {esc(n)}</li>" for n in bundle.degradations)
        + "</ul></div>"
        if bundle.degradations
        else ""
    )

    exports = " ".join(
        f'<a class="btn ghost sm" href="/console/reports/{esc(report_id)}/export?fmt={f.value}">{f.value}</a>'
        for f in (ExportFormat.PDF, ExportFormat.XLSX, ExportFormat.CSV, ExportFormat.JSON)
    )
    workflow = _workflow_form(report_id, report.review_status, bundle.plan.blocking_count)

    tabs = "".join(
        f'<a href="/reports/{esc(report_id)}?tab={key}"'
        f'{CURRENT if tab == key else ""}>{esc(label)} '
        f'<span class="small">{count}</span></a>'
        for key, label, count in (
            ("claims", "Claims", len(report.verdicts)),
            ("findings", "Findings", len(report.findings)),
            ("plan", "Remediation", len(bundle.plan.items)),
        )
    )

    if tab == "findings":
        content = _findings_html(report.findings)
    elif tab == "plan":
        content = _plan_html(bundle.plan)
    else:
        content = _claims_html(report.verdicts, panels)

    body = (
        header
        + caveat
        + f'<div class="card"><h3>Export</h3>{exports}</div>'
        + workflow
        + f'<div class="tabs">{tabs}</div>'
        + content
    )
    return HTMLResponse(
        page(report.document.title or "Report", body, active="/reports",
             user_email=_account_label(principal), environment=_environment_label(container))
    )


@router.post("/console/reports/{report_id}/review")
def review(
    request: Request,
    report_id: str,
    to_status: Annotated[str, Form()],
    comment: Annotated[str, Form()] = "",
    session: Annotated[Optional[str], Cookie(alias=COOKIE)] = None,
) -> Response:
    container = get_container()
    principal = _principal(container, session)
    if principal is None:
        return _login_redirect(f"/reports/{report_id}")

    stored = container.store.get_report(report_id)
    if stored is None:
        return RedirectResponse(f"/reports/{report_id}", status_code=303)

    target = ReviewStatus(to_status)
    blockers = stored.bundle.plan.blocking_count if stored.bundle else 0

    # The same gate the API enforces: content with unresolved blockers cannot be
    # approved. Duplicated here rather than delegated because a UI that silently
    # allowed it would be worse than one that never offered the button.
    if target in (ReviewStatus.APPROVED, ReviewStatus.PUBLISHED) and blockers:
        return HTMLResponse(
            page(
                "Cannot approve",
                f'<h1>Cannot approve</h1><div class="err">This report has {blockers} '
                "unresolved blocking item(s). Resolve them and re-run verification before "
                'approving.</div><p><a class="btn ghost" href="/reports/'
                f'{esc(report_id)}">Back to report</a></p>',
                user_email=_account_label(principal),
            ),
            status_code=409,
        )

    try:
        principal.require(Permission.REVIEW_APPROVE)
        container.store.transition_review(
            report_id,
            to_status=target,
            actor_email=principal.email,
            actor_id=principal.user_id,
            comment=comment,
        )
        container.audit.record(
            action=AuditAction.REVIEW_TRANSITIONED,
            principal=principal,
            resource_type="report",
            resource_id=report_id,
            dealer_slug=stored.dealer_slug,
            detail={
                "from": stored.review_status.value,
                "to": target.value,
                "comment": comment,
                "surface": "console",
            },
            ip_address=_client_ip(request),
        )
    except ATEError as exc:
        return HTMLResponse(
            page("Not allowed", f'<h1>Not allowed</h1><div class="err">{esc(exc.message)}</div>'),
            status_code=exc.http_status,
        )
    return RedirectResponse(f"/reports/{report_id}", status_code=303)


@router.get("/console/reports/{report_id}/export")
def export(
    request: Request,
    report_id: str,
    fmt: str = "PDF",
    session: Annotated[Optional[str], Cookie(alias=COOKIE)] = None,
) -> Response:
    container = get_container()
    principal = _principal(container, session)
    if principal is None:
        return _login_redirect(f"/reports/{report_id}")

    stored = container.store.get_report(report_id)
    if stored is None or stored.bundle is None:
        return HTMLResponse(page("Not found", "<h1>Report not found</h1>"), status_code=404)

    try:
        result = container.reporting.export(stored.bundle, ExportFormat(fmt))
    except ATEError as exc:
        return HTMLResponse(
            page("Export failed", f'<h1>Export failed</h1><div class="err">{esc(exc.message)}</div>'),
            status_code=exc.http_status,
        )
    # An export is the moment a report leaves the platform, so it is recorded even
    # though it changes nothing.
    container.audit.record(
        action=AuditAction.REPORT_EXPORTED,
        principal=principal,
        resource_type="report",
        resource_id=report_id,
        dealer_slug=stored.dealer_slug,
        detail={"format": fmt, "bytes": len(result.content), "surface": "console"},
        ip_address=_client_ip(request),
    )
    return Response(
        content=result.content,
        media_type=result.media_type,
        headers={"Content-Disposition": f'attachment; filename="{result.filename}"'},
    )


# ---------------------------------------------------------------------------
# Clients and admin
# ---------------------------------------------------------------------------


@router.get("/clients", response_class=HTMLResponse)
def clients(session: Annotated[Optional[str], Cookie(alias=COOKIE)] = None) -> Response:
    container = get_container()
    principal = _principal(container, session)
    if principal is None:
        return _login_redirect("/clients")

    rows = "".join(
        f'<tr class="row"><td><a href="/clients/{esc(d.slug)}">{esc(d.name)}</a></td>'
        f"<td>{esc(d.brand)}</td><td>{esc(d.dealer_group or '—')}</td>"
        f'<td class="num">{len(container.repository.records_in_scope(container.repository.scope_for(d.slug)))}</td>'
        f"<td>{badge('Complete', 'ok') if d.is_populated else badge(f'{len(d.intake_gaps)} gaps', 'warn')}</td></tr>"
        for d in container.repository.list_dealers()
        if principal.can_access_dealer(d.slug)
    )
    body = f"""
    <h1>Clients</h1>
    <p class="sub">Each dealership has an independent knowledge base. Content is never
    checked against another dealership&rsquo;s data.</p>
    <div class="card"><table><thead><tr><th>Dealership</th><th>Brand</th><th>Group</th>
      <th>Records</th><th>Intake</th></tr></thead><tbody>{rows}</tbody></table></div>"""
    return HTMLResponse(page("Clients", body, active="/clients", user_email=_account_label(principal),
             environment=_environment_label(container)))


@router.get("/clients/{slug}", response_class=HTMLResponse)
def client_detail(
    slug: str, session: Annotated[Optional[str], Cookie(alias=COOKIE)] = None
) -> Response:
    container = get_container()
    principal = _principal(container, session)
    if principal is None:
        return _login_redirect(f"/clients/{slug}")

    try:
        scope = container.repository.scope_for(slug)
    except ATEError as exc:
        return HTMLResponse(
            page("Not found", f'<h1>Not found</h1><div class="err">{esc(exc.message)}</div>'),
            status_code=exc.http_status,
        )
    if not principal.can_access_dealer(slug):
        return HTMLResponse(page("Not authorized", "<h1>Not authorized</h1>"), status_code=403)

    profile = container.repository.profile(scope)
    records = container.repository.records_in_scope(scope)
    packs = [
        p.key for p in container.knowledge_base.spec_packs
        if p.make.lower() == profile.brand.lower()
    ]

    gaps = (
        ""
        if not profile.intake_gaps
        else '<div class="card"><h3 class="warn">Knowledge-base intake gaps</h3>'
        '<p class="small">Claims depending on these resolve to <em>Unsupported</em> with the '
        "gap named in the verdict — the engine reports what it does not know rather than "
        'substituting a plausible value.</p><ul class="plain">'
        + "".join(f"<li>· {esc(g)}</li>" for g in profile.intake_gaps)
        + "</ul></div>"
    )

    spec_html = (
        " ".join(badge(p) for p in sorted(packs))
        if packs
        else f'<div class="gap">No {esc(profile.brand)} specification packs are loaded. '
        "Every vehicle claim for this dealership resolves to Unsupported until an OEM feed "
        "is ingested.</div>"
    )

    collections = "".join(
        f'<li class="mono">{esc(c)} <span class="small">'
        f'({sum(1 for r in records if r.collection == c)})</span></li>'
        for c in sorted({r.collection for r in records})
    )
    group = f" · {esc(profile.dealer_group)}" if profile.dealer_group else ""
    stats = stats_grid(
        [
            ("Records", len(records), ""),
            ("Inventory", len(profile.inventory), ""),
            ("Lease offers", len(profile.lease_offers), ""),
            ("Finance offers", len(profile.finance_offers), ""),
            ("QA rules", len(container.repository.qa_rules(scope)), ""),
        ]
    )

    body = f"""
    <h1>{esc(profile.name)}</h1>
    <p class="sub">{esc(profile.brand)}{group}
      · trust level {esc(profile.provenance.trust_level.value)}</p>
    {gaps}
    <div class="grid two">
      <div class="card"><h3>Knowledge base</h3>
        {stats}
        <h3 style="margin-top:18px">OEM specification packs</h3>{spec_html}</div>
      <div class="card"><h3>Collections indexed</h3>
        <ul class="plain">{collections}</ul></div>
    </div>"""

    return HTMLResponse(page(profile.name, body, active="/clients", user_email=_account_label(principal),
             environment=_environment_label(container)))


@router.get("/console/admin", response_class=HTMLResponse)
def admin(session: Annotated[Optional[str], Cookie(alias=COOKIE)] = None) -> Response:
    container = get_container()
    principal = _principal(container, session)
    if principal is None:
        return _login_redirect("/console/admin")

    health = container.health()
    knowledge = health["knowledge"]  # type: ignore[index]
    issues = container.knowledge_base.issues

    issue_html = (
        empty("No knowledge-base issues.")
        if not issues
        else "<ul class='plain'>"
        + "".join(
            f'<li>{badge("ERROR", "bad") if i.fatal else badge("warn", "warn")} '
            f'<span class="mono">{esc(i.path)}</span><div class="small">{esc(i.message)}</div></li>'
            for i in issues
        )
        + "</ul>"
    )

    body = f"""
    <h1>Administration</h1>
    <p class="sub">Engine {esc(health['engine_version'])} · {esc(health['environment'])}</p>
    <div class="grid two">
      <div class="card"><h3>Knowledge base</h3>
        {stats_grid([
          ("Dealerships", knowledge["clients"], ""),
          ("Brands", knowledge["brands"], ""),
          ("Spec packs", knowledge["spec_packs"], ""),
          ("Records", knowledge["records"], ""),
        ])}
        <form method="post" action="/console/admin/reindex" style="margin-top:16px">
          <button type="submit">Reindex knowledge base</button></form></div>
      <div class="card"><h3>Dependencies</h3>
        <ul class="plain">
          <li>{badge('Adjudicator', 'ok' if container.llm.available else 'muted')}
            — {esc(container.settings.claude_model) if container.llm.available
                  else 'deterministic engine (development environment)'}</li>
          <li>{badge('Storage', 'ok' if container.store.persistent else 'muted')}
            — {esc(_storage_label(container))}</li>
          <li>{badge('Retrieval', 'ok')} — hybrid BM25 + vector, {knowledge['records']} records</li>
          <li>{badge('Posture', 'ok' if container.settings.strict_dependencies else 'muted')}
            — {'strict: missing dependencies block startup' if container.settings.strict_dependencies
               else 'relaxed: ATE_STRICT_DEPENDENCIES=false'}</li>
        </ul></div>
    </div>
    <div class="card"><h3>Knowledge-base issues</h3>{issue_html}</div>"""
    return HTMLResponse(page("Admin", body, active="/console/admin", user_email=_account_label(principal),
             environment=_environment_label(container)))


@router.post("/console/admin/reindex")
def reindex(
    request: Request,
    session: Annotated[Optional[str], Cookie(alias=COOKIE)] = None,
) -> Response:
    container = get_container()
    principal = _principal(container, session)
    if principal is None:
        return _login_redirect("/console/admin")
    try:
        principal.require(Permission.KNOWLEDGE_WRITE)
        stats = container.reload_knowledge()
        # Knowledge is what every verdict rests on, so a reindex is recorded with the
        # resulting counts: it lets a later reader tie a verdict to the data behind it.
        container.audit.record(
            action=AuditAction.KNOWLEDGE_REINDEXED,
            principal=principal,
            resource_type="knowledge",
            detail={**{k: v for k, v in stats.items() if k != "issues"}, "surface": "console"},
            ip_address=_client_ip(request),
        )
    except ATEError as exc:
        return HTMLResponse(
            page("Not allowed", f'<h1>Not allowed</h1><div class="err">{esc(exc.message)}</div>'),
            status_code=exc.http_status,
        )
    return RedirectResponse("/console/admin", status_code=303)


# ---------------------------------------------------------------------------
# Fragments
# ---------------------------------------------------------------------------


def _storage_label(container: Container) -> str:
    """Name the actual engine rather than a category, so the panel is verifiable."""
    if not container.store.persistent:
        return "in-process (not durable)"
    return "SQLite (durable, local file)" if container.settings.is_sqlite else "Postgres (durable)"


def _environment_label(container: Container) -> Optional[str]:
    """Chip text, or `None` in a fully-configured deployment.

    A production instance shows nothing: it cannot start unless it has an adjudicator
    and a database, so there is no posture worth flagging.
    """
    if container.settings.strict_dependencies:
        return None
    return "development"


def _score_class(score: float) -> str:
    return "ok" if score >= 95 else "warn" if score >= 80 else "bad"


def _claims_html(verdicts, panels) -> str:  # noqa: ANN001
    # Blocking first: document order is how the writer thinks, risk order is how the
    # reviewer works.
    ordered = sorted(
        verdicts,
        key=lambda v: (v.status.value == "VERIFIED", -v.severity.rank, -(1 - v.confidence)),
    )
    if not ordered:
        return empty("No factual claims were extracted from this document.")

    out = []
    for v in ordered:
        panel = panels.get(v.id)
        evidence = "".join(
            f'<div class="evidence"><strong>{esc(e.title)}</strong> '
            f'{badge(e.trust_label, "ok" if e.can_substantiate else "warn")}'
            f'{badge("outside validity window", "orange") if not e.in_force else ""}'
            f'<div class="verbatim">&ldquo;{esc(e.excerpt)}&rdquo;</div>'
            f'<div class="small">{esc(e.source_label)} · {esc(e.validity)} · '
            f'<span class="mono">{esc(e.locator)}</span></div></div>'
            for e in (panel.items if panel else [])
        )
        missing = (
            '<div class="gap"><strong>Evidence that would settle this:</strong><ul class="plain">'
            + "".join(f"<li>· {esc(m)}</li>" for m in v.missing_evidence)
            + "</ul></div>"
            if v.missing_evidence
            else ""
        )
        fix = (
            f'<div class="fix"><strong>Recommended correction.</strong> '
            f"{esc(v.recommended_correction)}</div>"
            if v.recommended_correction
            else ""
        )
        notes = (
            '<div class="small" style="margin-top:10px"><strong>Policy gates:</strong> '
            + " ".join(esc(n) for n in v.policy_notes)
            + "</div>"
            if v.policy_notes
            else ""
        )

        out.append(f"""
        <details class="claim">
          <summary>
            <div style="flex:1">
              <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
                {badge(v.status.value.replace('_',' ').title(), STATUS_CLASS.get(v.status.value,'muted'))}
                {badge(v.severity.value.title(), SEVERITY_CLASS.get(v.severity.value,'muted'))}
                <span class="small">{esc(v.category.value.replace('_',' ').lower())}</span>
                <span class="small">confidence {v.confidence:.2f}</span>
              </div>
              <p class="claim-text">{esc(v.claim_text)}</p>
              <div class="loc">{esc(v.claim_locator)}</div>
            </div>
          </summary>
          <div class="body">
            <h3>Assessment</h3>
            <p style="margin:0 0 12px">{esc(v.explanation)}</p>
            <div class="small">Adjudicated by <strong>{esc(v.adjudicator)}</strong>
              {f" · trusted source: {esc(v.trusted_source.value)}" if v.trusted_source else ""}</div>
            {f'<h3 style="margin-top:16px">Evidence ({len(panel.items) if panel else 0})</h3>{evidence}' if evidence else ''}
            {missing}{fix}{notes}
          </div>
        </details>""")
    return "".join(out)


def _findings_html(findings) -> str:  # noqa: ANN001
    if not findings:
        return empty(
            "No document-level findings: no contradictions, fabrications, expired offers, "
            "unsupported marketing claims, or compliance violations were detected."
        )
    return "".join(
        f"""<div class="card">
          <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
            {badge(f.severity.value.title(), SEVERITY_CLASS.get(f.severity.value,'muted'))}
            <span class="small">{esc(f.type.value.replace('_',' ').lower())}</span>
          </div>
          <h3 style="margin-top:10px">{esc(f.title)}</h3>
          <p style="margin:0 0 10px">{esc(f.description)}</p>"""
        + "".join(
            f'<div class="evidence verbatim">&ldquo;{esc(q)}&rdquo;</div>' for q in f.quotes[:4]
        )
        + f'<div class="fix"><strong>Recommendation.</strong> {esc(f.recommendation)}</div>'
        + (
            f'<div class="small" style="margin-top:8px">Locations: {esc(" · ".join(f.locators))}</div>'
            if f.locators
            else ""
        )
        + "</div>"
        for f in findings
    )


def _plan_html(plan) -> str:  # noqa: ANN001
    if not plan.items:
        return empty("Nothing to remediate. Every claim resolved against a trusted source.")
    rows = "".join(
        f"""<div class="card" style="border-left:3px solid var(--{'bad' if i.blocking else 'border'})">
          <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
            <span class="small mono">{i.order:02d}</span>
            {badge('Blocks publication','bad') if i.blocking else badge('Advisory','muted')}
            {badge(i.severity.value.title(), SEVERITY_CLASS.get(i.severity.value,'muted'))}
          </div>
          <h3 style="margin-top:10px">{esc(i.title)}</h3>
          <p style="margin:0 0 10px">{esc(i.reason)}</p>
          <div class="fix"><strong>Action.</strong> {esc(i.action)}</div>
        </div>"""
        for i in plan.items
    )
    return f'<div class="note">{esc(plan.summary)}</div>{rows}'


_TRANSITIONS = {
    ReviewStatus.DRAFT: [ReviewStatus.IN_REVIEW, ReviewStatus.REJECTED],
    ReviewStatus.IN_REVIEW: [
        ReviewStatus.APPROVED,
        ReviewStatus.CHANGES_REQUESTED,
        ReviewStatus.REJECTED,
    ],
    ReviewStatus.CHANGES_REQUESTED: [ReviewStatus.IN_REVIEW, ReviewStatus.REJECTED],
    ReviewStatus.APPROVED: [ReviewStatus.PUBLISHED, ReviewStatus.CHANGES_REQUESTED],
    ReviewStatus.PUBLISHED: [],
    ReviewStatus.REJECTED: [ReviewStatus.DRAFT],
}


def _workflow_form(report_id: str, status: ReviewStatus, blockers: int) -> str:
    targets = _TRANSITIONS.get(status, [])
    if not targets:
        return (
            f'<div class="card"><h3>Approval workflow</h3><p class="small">This report is '
            f"{esc(status.value.replace('_', ' ').lower())}. No further transitions are "
            "available.</p></div>"
        )
    warning = (
        f'<div class="err">{blockers} item(s) block publication. Approval is refused until '
        "they are resolved and verification is re-run.</div>"
        if blockers
        else ""
    )
    buttons = "".join(
        f'<button name="to_status" value="{t.value}" '
        f'class="btn {"ghost" if t not in (ReviewStatus.APPROVED, ReviewStatus.PUBLISHED) else ""}">'
        f"{esc(t.value.replace('_', ' ').title())}</button> "
        for t in targets
    )
    return f"""<div class="card"><h3>Approval workflow</h3>{warning}
      <form method="post" action="/console/reports/{esc(report_id)}/review">
        <label for="comment">Comment (recorded in the approval trail)</label>
        <input id="comment" name="comment" placeholder="Optional">
        <div style="margin-top:14px">{buttons}</div>
      </form></div>"""
