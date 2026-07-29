# Deploying to Vercel

Two Vercel projects from one repository:

| Project | Root Directory | Runtime | Serves |
|---|---|---|---|
| `ate-api` | repository root | Python 3.12 serverless | REST API, OpenAPI docs, built-in review console |
| `ate-web` | `frontend/` | Next.js 14 | Dashboard |

Splitting them is deliberate. The two have different runtimes, cold-start profiles and
rollback cadences, and a single project mixing a subdirectory Next app with Python
functions relies on override behaviour that breaks easily. The API project is also
fully usable on its own — it serves the review console at `/`, so a working UI does not
depend on the web project existing.

---

## 1. Provision Postgres

Any Postgres with pgvector works. Two routes, differing mainly in whether you need a
Python toolchain on your machine.

### Option A — Supabase (no local toolchain)

Best if `pip install alembic` on your laptop is the step you would rather skip. The
schema is applied by pasting SQL into a browser.

1. **supabase.com → New project.** Save the database password it shows you once.
2. **SQL Editor → New query.** Paste the whole of `backend/alembic/schema.sql` and run
   it. That file is generated from the migration, so the result is identical to
   `alembic upgrade head` — including the `alembic_version` row, so later migrations
   apply on top rather than replaying.
3. **Project Settings → Database → Connection string → Transaction pooler.** Copy it,
   substitute your password, and set it as `ATE_DATABASE_URL` in Vercel.

**Take the transaction pooler (port 6543), not the direct connection.** Supabase's
direct endpoint is IPv6-only on new projects and Vercel functions are IPv4, so a direct
URL fails to resolve. The pooler is also the right shape for serverless: hundreds of
short-lived function instances against a small number of Postgres backends.

The app detects a pooler from the URL and adapts — prepared statements off (a
transaction pooler moves you between backends mid-session, so a prepared statement
vanishes and psycopg fails with `prepared statement "_pg3_0" already exists` once the
deployment has warmed up), and `NullPool`, because pooling on top of pooling just holds
backends open. A `pgbouncer=true` parameter in a copied string is stripped; it is not a
libpq keyword and would otherwise abort the connection.

### Option B — Neon via the Vercel integration

Fewer steps if you are comfortable running a migration locally.

**Vercel Dashboard → Storage → Create Database → Neon**, connect it to `ate-api`. The
integration injects `POSTGRES_PRISMA_URL` / `DATABASE_URL` / `POSTGRES_URL`; the app
reads all three in that order and rewrites the driver, so nothing needs hand-copying.

Then apply the schema once from your machine:

```bash
cd backend
export ATE_DATABASE_URL='postgresql://…@ep-….neon.tech/ate?sslmode=require'
pip install -e ".[db]"
alembic upgrade head
```

The migration creates the tables **and** `CREATE EXTENSION vector`. On Neon, enable
pgvector first if your project predates its default availability.

---

## 2. Deploy the API project

```bash
vercel link          # Root Directory: repository root
vercel deploy --prod
```

Required environment variables (Production **and** Preview — preview deployments are
held to the same standard, because a preview that cannot verify would green-light
content on its way to production):

| Variable | Value |
|---|---|
| `ANTHROPIC_API_KEY` | `sk-ant-…` |
| `ATE_JWT_SECRET` | `python -c "import secrets; print(secrets.token_urlsafe(64))"` |
| `ATE_CORS_ORIGINS` | `https://ate-web.vercel.app` (the web project's origin) |
| `ATE_BOOTSTRAP_ADMIN_EMAIL` | your first admin account |
| `ATE_BOOTSTRAP_ADMIN_PASSWORD` | a strong password — omit and one is generated into the logs |
| `ATE_CURRENT_MODEL_YEAR` | e.g. `2026` |

`ATE_ENV` is not required: Vercel sets `VERCEL_ENV`, and the app derives its posture
from it.

### Running without an adjudicator

`ANTHROPIC_API_KEY` is required by default. To deploy without one, set
`ATE_REQUIRE_ADJUDICATOR=false`.

What still runs: exact specification comparison (a wrong horsepower figure is `FALSE`
with the correction attached), closed-world entity checks (a trim that does not exist is
a hallucination), offer effective-dating, model-year currency, internal contradictions,
unsupported superlatives, OEM terminology rules, and every declarative QA rule.

What is lost: linguistic judgement. Implicit and compound claims are under-split, and
anything needing interpretation resolves to `NEEDS_HUMAN_REVIEW` rather than being
decided. Each report states this in its **coverage caveats**, so a reviewer sees the
reduced coverage on the artifact they are approving rather than having to know it.

**This does not waive durable storage.** `ATE_STRICT_DEPENDENCIES=false` would waive
both, and a deployment that loses reports loses them silently — which is why the two are
separate switches. Use `ATE_REQUIRE_ADJUDICATOR=false` in production, never
`ATE_STRICT_DEPENDENCIES=false`.

### Console access — decide this before the first deploy

`ATE_OPEN_CONSOLE` defaults to **on**: the review console opens with no sign-in step,
running as one shared full-access identity. On a laptop or a network-restricted host
that is the point. **A Vercel deployment is a public URL**, so leaving it on there means
anyone with the link reads client dealership content and can approve it.

| Variable | Value | Effect |
|---|---|---|
| `ATE_OPEN_CONSOLE` | `false` | Console requires sign-in. Set `ATE_BOOTSTRAP_ADMIN_EMAIL` and `ATE_BOOTSTRAP_ADMIN_PASSWORD` alongside it. |
| `ATE_OPEN_CONSOLE` | `true` (default) | Console opens directly. Only appropriate behind Vercel Authentication / an access proxy. |

Either way the JSON API keeps requiring a bearer token, and every console write is
recorded in the audit log — as a named user when signed in, as `console@local` when not.
The startup log states which posture is active, at WARNING level in production.

**A misconfigured deployment refuses traffic and says why.** Instead of starting in a
degraded state, the function serves a **503 setup page** naming each missing variable
and what it is for — in the browser as a page, to `/api/*` as a JSON error envelope.
Nothing verifies, nothing is stored, no endpoint returns content, so the page cannot be
mistaken for a working console.

It names variables, never values.

This replaced two earlier behaviours, both worse. The "deterministic mode" and
"ephemeral storage" warning banners let a half-working instance serve content checks it
could not actually complete. Raising during module import then fixed that but produced
`FUNCTION_INVOCATION_FAILED` — a page naming no cause, pointing at no variable, and
indistinguishable from a Vercel outage. The refusal is identical in both; only its
readability changed.

The same page appears when `ATE_DATABASE_URL` is set but unreachable, quoting the
driver's own error, so a wrong host or an unapplied migration is one page-load to
diagnose rather than a log dig.

---

## 3. Deploy the web project

```bash
cd frontend
vercel link          # Root Directory: frontend/
vercel deploy --prod
```

| Variable | Value |
|---|---|
| `NEXT_PUBLIC_API_BASE_URL` | `https://ate-api.vercel.app/api/v1` |

A production build without it fails at build time rather than shipping a bundle that
points at a developer's laptop.

Then set `ATE_CORS_ORIGINS` on the API project to this deployment's origin and redeploy
the API.

---

## 4. Verify

```bash
curl -s https://ate-api.vercel.app/ready | jq
# {"status":"ready","knowledge_records":176,"fatal_knowledge_issues":0,"retrieval_indexed":true}
```

`/ready` reports not-ready when the knowledge index is empty — an empty index makes
every claim look unsupported, which reads as a content problem and is actually an
infrastructure one.

Open `https://ate-api.vercel.app/` for the built-in console — directly, or via the
sign-in screen if you set `ATE_OPEN_CONSOLE=false` above. The Next.js dashboard at
`https://ate-web.vercel.app/` always signs in against the JSON API.

---

## Function configuration

From `vercel.json`:

| Setting | Value | Why |
|---|---|---|
| `memory` | 1769 MB | One full vCPU. Embedding the knowledge index at cold start is CPU-bound; lower tiers get a fraction of a core and roughly triple the cold start. |
| `maxDuration` | 300 s | Sized against the worst realistic run: a long page with an LLM adjudicator. Requires Pro or Fluid compute; on Hobby the ceiling is 60 s. |
| `includeFiles` | `{backend/app/**,knowledge/**}` | The knowledge tree is read from disk at cold start and must be in the bundle. |

No `runtime` is pinned. Files under `api/` are detected by extension, and pinning a
builder version ages into a build failure the moment Vercel retires it.

**`vercel.json` has no comment syntax.** Vercel validates it against a published schema
with `additionalProperties: false`, so a `"//"` key — the usual JSON-comment stand-in —
is rejected outright with *"should NOT have additional property"*. Explain configuration
choices here in this document instead; `backend/tests/test_deployment_posture.py` fails
the build if an unknown key reappears.

### Execution model

Verification runs **synchronously inside the request**. This is not a simplification —
it is the only correct model on Vercel. The execution context is frozen the moment a
response is returned, so anything handed to FastAPI's `BackgroundTasks` is silently
killed part-way through. A verification that appears to start and never finishes is the
worst possible failure for a publication gate.

Running inline is affordable because claims are adjudicated **concurrently**
(`ATE_MAX_VERIFY_WORKERS`, default 8). Claims are independent — each is retrieved and
judged against the same immutable knowledge base — so a 60-claim page costs roughly one
round trip rather than sixty. Results are reassembled in document order, so output is
deterministic regardless of completion order.

Size the worker count against your Anthropic concurrency allowance, not CPU count: each
worker is blocked on network I/O. Too high converts latency wins into 429s.

### Cold starts

The knowledge tree is parsed and indexed once per instance, outside the request path
(`api/index.py`). For the shipped tree — 11 dealerships, 176 records — that is a few
tens of milliseconds.

Retrieval indexes are held **in memory** rather than queried from pgvector. For a
per-dealer knowledge base this is both faster and simpler: no database round trip per
claim, and a claim triggers several retrievals. The crossover is roughly **50,000
records**; past that, the cold-start cost stops being free and `PgVectorStore`
(`app/modules/retrieval/vector_store.py`) should back the vector channel instead. The
schema and index are already created by the migration.

---

## What does not run on Vercel

**Playwright JavaScript rendering.** The browser binary is ~400 MB, far past the
function bundle limit, so it is excluded from `requirements.txt`. Static URL ingestion
(httpx) works. For dealer inventory and offer widgets that assemble client-side, run
`app/workers/runner.py` on a container platform — Fly.io, Railway, Render, ECS — sharing
the same `ATE_DATABASE_URL`.

**The Redis queue.** Only the standalone worker uses it. Serverless functions execute
inline and do not enqueue.

Neither affects the API's correctness: URL ingestion returns a precise
`unsupported_format` error naming the missing capability rather than silently returning
an empty page.

---

## Operational notes

**Connection pooling.** Every cold start opens a new connection. Neon's pooled endpoint
(`-pooler` in the host) handles this; a direct Postgres endpoint will exhaust
`max_connections` under load. Use the pooled URL.

**Secrets.** `ANTHROPIC_API_KEY` and `ATE_JWT_SECRET` are Vercel environment variables,
never committed. Rotating `ATE_JWT_SECRET` invalidates every session immediately, which
is the intended emergency lever.

**Knowledge-base updates.** The tree is bundled with the deployment and read-only, so
changing a spec pack means a redeploy. That is the desired property: knowledge is
versioned in git and every report can be traced to the commit that produced it.

**Regions.** Put the function in the same region as the database. A cross-region hop on
every query is the single largest avoidable latency in this system.
