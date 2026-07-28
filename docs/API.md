# API reference

Base path `/api/v1`. Interactive docs at `/docs`; the OpenAPI document at
`/openapi.json` is generated from the route signatures and is authoritative.

---

## Conventions

**Authentication.** `Authorization: Bearer <access_token>`. Tokens are HS256 JWTs;
access tokens live 30 minutes by default, refresh tokens 14 days.

**Errors.** One envelope from every endpoint and every layer:

```json
{ "error": { "code": "cross_tenant_access_denied",
             "message": "Scope is bound to dealer 'dalton-toyota'; refusing access to 'dalton-subaru'.",
             "details": {} } }
```

Branch on `code`, never on `message`. Codes: `validation_error`, `not_found`,
`dealer_not_found`, `conflict`, `unsupported_format`, `authentication_failed`,
`not_authorized`, `cross_tenant_access_denied`, `knowledge_validation_error`,
`ingestion_failed`, `adjudication_failed`, `llm_provider_error`, `export_failed`,
`internal_error`.

**Headers.** Every response carries `x-request-id` and `x-response-time-ms`. Send your
own `x-request-id` to correlate with your logs.

---

## Roles and permissions

| Permission | Viewer | Editor | QA Specialist | Admin |
|---|:--:|:--:|:--:|:--:|
| `content:read`, `verification:read`, `report:read`, `client:read`, `knowledge:read` | ● | ● | ● | ● |
| `content:upload`, `verification:run`, `report:export`, `review:comment` | | ● | ● | ● |
| `review:approve`, `review:publish`, `audit:read` | | | ● | ● |
| `knowledge:write`, `client:write`, `user:manage` | | | | ● |

Two boundaries are deliberate. **Editors cannot approve their own work** — approval is
the moment the agency accepts liability. **Only admins can write the knowledge base** —
anyone who can silently edit a spec record can make any claim verify.

A `Principal` may also carry `dealer_scopes`. When non-empty, every request touching
another dealership returns `403` and is written to the audit log as a security event.

---

## Auth

### `POST /auth/login`

```json
{ "email": "qa@agency.com", "password": "…" }
```

→ `200` `{ access_token, refresh_token, token_type, expires_in_seconds, user }`

Returns an identical `401` message for an unknown account and a wrong password, and
runs a hash comparison either way, so the endpoint is neither a timing nor a content
oracle for account enumeration.

### `POST /auth/refresh` → new token pair · `GET /auth/me` → the caller

---

## Clients

### `GET /clients`
Dealerships the caller may see. Includes `is_populated` and `intake_gaps` so a UI can
warn before a run that dealer-level claims will resolve to `UNSUPPORTED`.

### `GET /clients/{slug}`
Detail: contact, departments, record counts, loaded OEM spec packs, intake gaps.

### `GET /clients/{slug}/knowledge?collection=oem.spec&limit=200`
Backs the source viewer. Scoped — it cannot surface another tenant's records.

---

## Verification

All three intake endpoints return `202` with a `RunSummary`; the work happens in the
background and the client polls the run.

### `POST /verification/text`

```json
{ "dealer_slug": "dalton-toyota",
  "content": "The 2026 Toyota Camry LE produces 225 horsepower…",
  "content_type": "BLOG_ARTICLE",
  "source_format": "MARKDOWN",
  "title": "2026 Camry Review" }
```

`source_format` is optional — omitted, the format is sniffed from the content.

### `POST /verification/upload`
`multipart/form-data`: `dealer_slug`, `content_type`, `file`. Accepts `.txt`, `.md`,
`.html`, `.pdf`, `.docx`.

### `POST /verification/url`

```json
{ "dealer_slug": "dalton-toyota", "url": "https://…",
  "content_type": "LANDING_PAGE", "render_javascript": true }
```

Set `render_javascript` for pages whose offers and inventory are assembled
client-side — the facts most in need of checking are often absent from the raw HTML.

### `GET /verification/runs/{id}`

```json
{ "id": "run_…", "status": "VERIFYING", "progress": 0.62,
  "stage_detail": "Verified 31 of 50 claim(s)", "report_id": null }
```

`status` walks `QUEUED → INGESTING → EXTRACTING → VERIFYING → ANALYZING → REPORTING →
COMPLETED | FAILED`. Poll every 1–2 seconds; `report_id` is populated on completion.

### `GET /verification/runs?dealer_slug=&limit=`

---

## Reports

### `GET /reports?dealer_slug=&review_status=&q=&limit=&offset=`

### `GET /reports/{id}`
The full report: executive summary, every verdict with its evidence, findings, and the
remediation plan.

```json
{
  "summary": { "truth_score": 41.2, "total_claims": 38, "verified_claims": 22,
               "critical_errors": 3,
               "publication_recommendation": "DO NOT PUBLISH — 3 critical claim(s)…" },
  "verdicts": [{
    "status": "FALSE", "severity": "CRITICAL", "confidence": 0.94,
    "claim_text": "The 2026 Camry XSE produces 260 horsepower.",
    "claim_locator": "2026 Camry › Performance › Paragraph #4",
    "explanation": "The claim states 260 horsepower, but trusted source '2026 Toyota Camry XSE — horsepower' records horsepower as 232 hp…",
    "recommended_correction": "Change the figure to match the specification: the 2026 Toyota Camry XSE has a horsepower of 232 hp.",
    "evidence": [{ "title": "2026 Toyota Camry XSE — horsepower",
                   "excerpt": "The 2026 Toyota Camry XSE has a horsepower of 232 hp.",
                   "trust_label": "Official OEM data", "can_substantiate": true,
                   "locator": "knowledge/oem/toyota/specs/2026-camry.yaml#trims[1].horsepower" }]
  }],
  "blocking_count": 5,
  "degradations": ["No LLM provider configured — claims were extracted by the deterministic rule set only."]
}
```

`degradations` is not decoration. It states what the run could *not* do, and anyone
signing off on the content needs it.

### `GET /reports/{id}/payload`
The immutable JSON snapshot as generated. Reports are never regenerated from live data
— if the knowledge base is corrected next week, last week's report must still read
exactly as it did when someone signed off on it.

### `GET /reports/{id}/history` · `GET /reports/{id}/approvals`

### `POST /reports/{id}/review`

```json
{ "to_status": "APPROVED", "comment": "Corrections applied and re-verified." }
```

Legal transitions:

```
DRAFT ─→ IN_REVIEW ─→ APPROVED ─→ PUBLISHED
  │          │  ├─→ CHANGES_REQUESTED ─→ IN_REVIEW
  └──────────┴──┴─→ REJECTED ─→ DRAFT
```

Anything else returns `409` with the allowed set in `details`.

**Approving with unresolved blockers returns `409`.** The workflow will not let a
reviewer wave through content the engine says is not publishable — that gate is the
product.

### `POST /reports/{id}/export`

```json
{ "format": "PDF", "include_evidence": true, "include_passing_claims": true }
```

Returns the binary with `Content-Disposition`. Formats: `PDF`, `XLSX`, `CSV`, `JSON`.
Without ReportLab installed, `PDF` returns print-ready HTML carrying a banner
explaining why.

---

## Admin

| Endpoint | Permission | Purpose |
|---|---|---|
| `GET /admin/health` | `knowledge:read` | Knowledge, retrieval, LLM, and storage status |
| `GET /admin/knowledge/issues` | `knowledge:read` | Why claims may be resolving to `UNSUPPORTED` |
| `POST /admin/knowledge/reindex` | `knowledge:write` | Reload the tree and rebuild retrieval in place |
| `GET /admin/users` · `POST /admin/users` · `PATCH /admin/users/{id}/role` | `user:manage` | Accounts |
| `GET /admin/audit?limit=&actor_id=&dealer_slug=&action=` | `audit:read` | Audit log, including denials |

Unauthenticated probes: `GET /health` (liveness) and `GET /ready` (readiness — reports
not-ready when the knowledge index is empty, because an empty index makes every claim
look unsupported).

---

## Worked example

```bash
TOKEN=$(curl -s localhost:8000/api/v1/auth/login \
  -H 'content-type: application/json' \
  -d '{"email":"qa@agency.com","password":"…"}' | jq -r .access_token)

RUN=$(curl -s localhost:8000/api/v1/verification/text \
  -H "authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"dealer_slug":"dalton-toyota","content":"The 2026 Camry LE makes 225 horsepower.","content_type":"BLOG_ARTICLE"}' \
  | jq -r .id)

until [ "$(curl -s localhost:8000/api/v1/verification/runs/$RUN \
           -H "authorization: Bearer $TOKEN" | jq -r .status)" = "COMPLETED" ]; do sleep 1; done

REPORT=$(curl -s localhost:8000/api/v1/verification/runs/$RUN \
         -H "authorization: Bearer $TOKEN" | jq -r .report_id)

curl -s localhost:8000/api/v1/reports/$REPORT -H "authorization: Bearer $TOKEN" \
  | jq '{score: .summary.truth_score, blockers: .blocking_count,
         failures: [.verdicts[] | select(.status != "VERIFIED") | {status, claim: .claim_text}]}'
```

---

## Rate limits and sizes

Not enforced in the application — deploy behind a gateway and apply limits there.
Suggested starting points: 60 verification runs/minute per organisation, 600
reads/minute, 25 MB upload cap. A verification run is orders of magnitude more
expensive than a read, so they need separate buckets.
