# Automotive Truth Engine (ATE)

The final quality gate for automotive content before publication.

ATE is **not** a grammar checker, **not** an SEO tool, and **not** a chatbot. It is an
evidence-grounded verification platform: every factual statement in a piece of content is
extracted, classified, and checked against trusted sources — the client knowledge base,
OEM specifications, OEM press material, internal QA rules, and the internal style guide.

**Core invariant:** a claim can never be marked `VERIFIED` unless the engine holds at least
one retrieved evidence record from a trusted source that supports it. This is enforced in
code (`app/modules/verification/policy.py`), not merely requested in a prompt. If a claim
cannot be proven, ATE says so, explains *which* evidence is missing, and recommends the
correct replacement text.

---

## Table of contents

- [What it does](#what-it-does)
- [Repository layout](#repository-layout)
- [Quick start](#quick-start)
- [How verification works](#how-verification-works)
- [Adding a dealership (no code changes)](#adding-a-dealership-no-code-changes)
- [Adding an OEM (no code changes)](#adding-an-oem-no-code-changes)
- [Data honesty & seed data](#data-honesty--seed-data)
- [Documentation](#documentation)
- [Project status](#project-status)

---

## What it does

| Stage | Module | Output |
|---|---|---|
| 1. Ingest | `modules/ingestion` | Normalized document (text, MD, HTML, PDF, DOCX, URL) with headings/tables/lists preserved |
| 2. Extract | `modules/extraction` | Atomic, independently checkable factual statements with source offsets |
| 3. Classify | `modules/extraction/classifier` | One of 23 claim categories + severity weighting |
| 4. Retrieve | `modules/retrieval` | Tenant-scoped hybrid search (BM25 + pgvector) over the dealer's KB and its brand's OEM pack |
| 5. Verify | `modules/verification` | Status, confidence, trusted source, supporting evidence, explanation, correction, severity |
| 6. Analyze | `modules/analysis` | Contradictions, hallucinations, outdated content, unsupported marketing, OEM compliance |
| 7. Recommend | `modules/recommendation` | Concrete replacement text per finding, ordered by severity |
| 8. Report | `modules/reporting` | Executive summary + Truth Score, exportable to JSON / CSV / XLSX / PDF |

Verification statuses: `VERIFIED`, `FALSE`, `UNSUPPORTED`, `AMBIGUOUS`, `OUTDATED`,
`NEEDS_HUMAN_REVIEW`. Severities: `CRITICAL`, `HIGH`, `MEDIUM`, `LOW`.

---

## Repository layout

```
.
├── knowledge/                  # Data-driven knowledge base — no code changes to extend
│   ├── clients/                # One YAML per dealership (11 seeded)
│   ├── oem/<brand>/            # Per-manufacturer specs, terminology, disclaimers
│   ├── qa_rules/               # Internal QA rule packs
│   └── style_guides/           # Internal + client style guides
├── backend/
│   ├── app/
│   │   ├── core/               # Config, DI container, security, errors, clock
│   │   ├── domain/             # Pure domain model + scoring (no I/O, no framework)
│   │   ├── modules/            # The 11 platform modules (see docs/ARCHITECTURE.md)
│   │   ├── api/v1/             # FastAPI routers
│   │   ├── db/                 # SQLAlchemy models + session
│   │   ├── web/                # Built-in server-rendered console (no Node required)
│   │   └── workers/            # Background verification pipeline
│   └── tests/
├── frontend/                   # Next.js 14 + TypeScript + Tailwind + shadcn/ui dashboard
├── docs/                       # Architecture, verification rules, KB spec, API, operations
└── docker-compose.yml          # Postgres+pgvector, Redis, API, worker, web
```

---

## Quick start

### 1. Deterministic core only (no external services)

The domain layer, knowledge-base loader, rule-based extraction, analyzers, and scoring run
with just `pydantic` and `pyyaml`. This is the fastest way to see the engine work:

```bash
cd backend
python3 -m scripts.demo_offline            # runs the full offline pipeline on a sample article
python3 -m scripts.validate_knowledge      # validates every YAML file in knowledge/
```

`demo_offline` prints extracted claims, retrieved evidence, verdicts, and the Truth Score
using only the deterministic (non-LLM) path. See [Project status](#project-status).

### 2. Vercel

Two projects from this repository — the API (Python functions, repository root) and the
dashboard (Next.js, `frontend/`). Full walkthrough:
[`docs/DEPLOYMENT_VERCEL.md`](docs/DEPLOYMENT_VERCEL.md).

A production or preview deployment **refuses to start** without an adjudicator, a
database, and a real signing secret — each missing variable is named in the cold-start
log. There is no degraded runtime state to warn about.

### 3. Full stack locally

```bash
cp .env.example .env            # set ANTHROPIC_API_KEY, JWT_SECRET, DATABASE_URL
docker compose up --build
# Console → http://localhost:8000          (built-in, no Node required)
# API     → http://localhost:8000/docs
# Web     → http://localhost:3000          (Next.js dashboard)
```

```bash
# Load the knowledge base into Postgres + pgvector
docker compose exec api python -m scripts.reindex_knowledge
```

### 4. Backend only — no Docker, no Node, no database server

The review console is served by the API process itself, so a browser UI needs nothing
but Python and SQLAlchemy:

```bash
cd backend
ATE_JWT_SECRET=$(python3 -c 'import secrets;print(secrets.token_urlsafe(48))') \
python3 -m uvicorn app.main:app --port 8000
```

Open **http://localhost:8000**. There is no sign-in step — the console loads straight
into the dashboard. Upload, claim viewer with inline evidence, findings, remediation
plan, approval workflow, exports, and dark mode all work.

**Console access.** `ATE_OPEN_CONSOLE` defaults to on: the console runs as one shared
full-access identity, so a URL is all anyone needs. This is access control, not an auth
bypass — permission checks, dealership scoping, and audit attribution all evaluate a
real principal, and every console write lands in the audit log as `console@local`. The
JSON API is unaffected and still requires a bearer token.

Right for a laptop, a demo, or a network-restricted host. On a publicly reachable URL it
makes client content publicly reachable: set `ATE_OPEN_CONSOLE=false` there, plus
`ATE_BOOTSTRAP_ADMIN_EMAIL` / `ATE_BOOTSTRAP_ADMIN_PASSWORD`, to restore the sign-in
screen. A session cookie always beats the shared identity, so flipping the setting never
invalidates anyone's session.

Storage defaults to a **file-backed SQLite database** at `backend/.data/ate.db` — ACID,
durable across restarts, created on first use with no migration step. Reports are the
record that content was checked before publication, so they persist here exactly as they
do in production; only the dialect differs. Point `ATE_DATABASE_URL` at Postgres when you
want the production engine locally.

`ATE_STRICT_DEPENDENCIES=false` is what makes this environment legal: it declares an
instance with no adjudicator configured, and the console marks the header `development`
and lists the resulting coverage caveats on each report. Production and preview default
to strict and refuse to start without an adjudicator and Postgres — SQLite is rejected
there explicitly — so that combination cannot reach a deployment by accident.

### 5. Local backend against Postgres

```bash
cd backend
python3.11 -m venv .venv && source .venv/bin/activate
pip install -e ".[api,db,llm,documents,export]"
export ATE_DATABASE_URL=postgresql+psycopg://ate:ate@localhost:5432/ate
alembic upgrade head          # Postgres schema is owned by Alembic, never autocreated
uvicorn app.main:app --reload
```

---

## How verification works

Every claim is resolved by a chain of explicit gates. The LLM is an *adjudicator over
retrieved evidence*, never a source of facts.

```
claim ──► retrieve (tenant-scoped, hybrid)
             │
             ├── no evidence ─────────────────────────► UNSUPPORTED  (missing_evidence listed)
             │
             └── evidence ──► adjudicate (Claude, evidence-only prompt)
                                 │
                                 ├── contradicted ────► FALSE        (correction from evidence)
                                 ├── supported ───────► gate: source tier + freshness + score
                                 │                        ├── pass ──► VERIFIED
                                 │                        └── fail ──► NEEDS_HUMAN_REVIEW
                                 ├── partial/unclear ─► AMBIGUOUS
                                 └── stale record ────► OUTDATED
```

Hard rules enforced in `policy.py` regardless of what the model returns:

1. **No evidence ⇒ never `VERIFIED`.** Empty evidence forces `UNSUPPORTED`.
2. **Cross-dealer isolation.** Retrieval is scoped to one `dealer_id`; a request for another
   dealer's records raises `CrossTenantAccessError`. One dealership is never compared to another.
3. **Brand isolation.** A dealer may only be checked against its own OEM pack.
4. **Trust ceiling.** Evidence carries a `trust_level`; unverified seed data caps the verdict at
   `NEEDS_HUMAN_REVIEW` and caps confidence.
5. **Effective dating.** Offers, incentives, and pricing outside their validity window resolve to
   `OUTDATED`, not `VERIFIED`.
6. **Explanation required.** A verdict without `explanation` + `trusted_source` fails validation.

Full rule catalogue: [`docs/VERIFICATION_RULES.md`](docs/VERIFICATION_RULES.md).

---

## Adding a dealership (no code changes)

Drop a YAML file into `knowledge/clients/` and reindex:

```bash
cp knowledge/clients/_TEMPLATE.yaml knowledge/clients/new-dealer.yaml
$EDITOR knowledge/clients/new-dealer.yaml
python -m scripts.validate_knowledge
python -m scripts.reindex_knowledge
```

The file is validated against `ClientProfile` (`modules/knowledge/schema.py`). Its `slug`
becomes the tenant key; every record it contains is isolated to that tenant.

## Adding an OEM (no code changes)

```bash
mkdir -p knowledge/oem/genesis/{specs,press}
cp knowledge/oem/_TEMPLATE/terminology.yaml knowledge/oem/genesis/terminology.yaml
# add spec packs under knowledge/oem/genesis/specs/<year>-<model>.yaml
python -m scripts.validate_knowledge && python -m scripts.reindex_knowledge
```

Manufacturers are discovered from the directory listing. `SUPPORTED_BRANDS` in
`domain/enums.py` is derived from the knowledge tree, not hard-coded logic.

---

## Data honesty & seed data

This repository ships **structural** knowledge-base files, not verified client data. Every
record carries a `trust_level`:

| `trust_level` | Meaning | Max verdict | Confidence ceiling |
|---|---|---|---|
| `oem_official` | Ingested from an official OEM specification feed | `VERIFIED` | 1.00 |
| `oem_press` | Official OEM press release / media site | `VERIFIED` | 0.95 |
| `client_verified` | Supplied by the client and signed off | `VERIFIED` | 0.95 |
| `client_supplied` | Supplied by the client, not yet signed off | `NEEDS_HUMAN_REVIEW` | 0.70 |
| `sample_unverified` | Seed/demo data shipped with this repo | `NEEDS_HUMAN_REVIEW` | 0.50 |

The 11 seeded dealer profiles have their structure filled in and their **unknown values left
`null` with `status: pending_intake`**. That is deliberate: an empty field must produce
"cannot be verified — the dealer's phone number is not in the knowledge base", never a guess.
`knowledge/clients/_example-motors.yaml` is a fully-populated **fictional** dealership so the
pipeline can be demonstrated end-to-end without inventing facts about a real business.

Replace seed data via the intake flow in [`docs/KNOWLEDGE_BASE.md`](docs/KNOWLEDGE_BASE.md).

---

## Documentation

| Doc | Contents |
|---|---|
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Module boundaries, dependency injection, data flow, extension points |
| [`docs/VERIFICATION_RULES.md`](docs/VERIFICATION_RULES.md) | Status semantics, severity matrix, confidence formula, Truth Score |
| [`docs/KNOWLEDGE_BASE.md`](docs/KNOWLEDGE_BASE.md) | YAML schemas, trust levels, intake and reindex workflow |
| [`docs/API.md`](docs/API.md) | REST surface, auth, RBAC, pagination, error envelope |
| [`docs/OPERATIONS.md`](docs/OPERATIONS.md) | Deployment, migrations, workers, observability, runbooks |
| [`docs/DEPLOYMENT_VERCEL.md`](docs/DEPLOYMENT_VERCEL.md) | Vercel topology, function sizing, execution model, cold starts |

---

## Project status

Implemented and runnable offline (stdlib + `pydantic` + `pyyaml`):

- Domain model, enums, confidence + Truth Score scoring
- Knowledge-base schema, loader, validator, tenant-scoped repository
- Ingestion normalizers for text / Markdown / HTML
- Rule-based claim extraction and classification
- Lexical retrieval (BM25) with tenant + brand scoping
- Contradiction, outdated, marketing-claim and OEM-compliance analyzers
- Verification policy gates, evidence assembly, recommendations
- Executive summary + JSON/CSV exporters

Implemented, requires the full dependency set:

- FastAPI application, JWT auth + RBAC, audit log, admin panel API
- Built-in server-rendered review console at `/` (dark mode, no build step)
- Fail-fast configuration validation: production cannot start degraded
- Concurrent claim adjudication (`ATE_MAX_VERIFY_WORKERS`), synchronous and
  serverless-safe — no work is handed to a context that will be frozen
- Vercel deployment manifests for both projects
- SQLAlchemy models, Alembic migration, Postgres/pgvector vector store
- Claude adjudicator (`claude-opus-5`) and optional OpenAI cross-check
- PDF/DOCX ingestion (PyMuPDF, python-docx) and URL ingestion (Playwright/BeautifulSoup)
- XLSX/PDF exporters, Redis-backed job queue
- Next.js dashboard

Not implemented (requires external contracts your organization must supply):

- Live OEM specification feeds — `knowledge/oem/**` ships sample packs, not licensed data
- Real dealer records — see [Data honesty & seed data](#data-honesty--seed-data)
