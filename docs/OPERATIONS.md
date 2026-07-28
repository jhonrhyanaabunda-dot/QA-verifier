# Operations

## Deployment shape

```
                  ┌──────────┐
   browser ──────▶│   web    │  Next.js (standalone)
                  └────┬─────┘
                       │
                  ┌────▼─────┐        ┌──────────────┐
                  │   api    │───────▶│  Postgres    │  reports, audit,
                  │ FastAPI  │        │  + pgvector  │  users, vectors
                  └────┬─────┘        └──────────────┘
                       │
                  ┌────▼─────┐        ┌──────────────┐
                  │  worker  │───────▶│    Redis     │  job queue
                  └──────────┘        └──────────────┘
                       │
                  ┌────▼──────────────────────────┐
                  │ knowledge/  (read-only mount) │
                  └───────────────────────────────┘
```

`api` and `worker` are stateless and scale horizontally. The knowledge tree is mounted
read-only into both — it is versioned in git, not edited in place on a server.

---

## First deployment

```bash
cp .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(64))"   # → ATE_JWT_SECRET
$EDITOR .env                                                    # secret, DB URL, API key

docker compose up --build -d
docker compose exec api alembic upgrade head
docker compose exec api python -m scripts.reindex_knowledge
docker compose logs api | grep "bootstrap administrator"        # one-time password
```

The bootstrap admin password is generated and logged **once**. There is no default
credential — a shipped default is the most reliable way to hand an attacker an admin
account. Change it after first login.

### Pre-flight checklist

- [ ] `ATE_JWT_SECRET` is 64+ random characters and unique per environment
- [ ] `ATE_ENV=production` (disables permissive CORS)
- [ ] `ATE_CURRENT_MODEL_YEAR` matches the current selling year
- [ ] `ANTHROPIC_API_KEY` set, or the degradation accepted knowingly
- [ ] `python -m scripts.validate_knowledge` exits 0
- [ ] TLS terminated upstream; the app never handles certificates
- [ ] Rate limits configured at the gateway (see `API.md`)

---

## Configuration that changes behaviour

Most settings are infrastructure. These four change what the engine *decides*, and
changing them changes what gets published:

| Setting | Default | Raise it to… | Lower it to… |
|---|---|---|---|
| `ATE_VERIFY_MIN_CONFIDENCE` | `0.70` | catch more marginal claims, at the cost of more specialist review | reduce review volume, accepting more risk |
| `ATE_CURRENT_MODEL_YEAR` | `2026` | — must track the selling year or stale content stops being flagged | — |
| `ATE_RETRIEVAL_TOP_K` | `8` | give the adjudicator more context per claim (slower, more tokens) | speed up runs, risking missed evidence |
| `ATE_HYBRID_VECTOR_WEIGHT` | `0.6` | favour semantic matching | favour exact figures and part names |

Treat changes to these as product decisions with a changelog entry, not as tuning.

---

## Health and readiness

| Probe | Meaning |
|---|---|
| `GET /health` | Process is alive. Use for liveness. |
| `GET /ready` | Knowledge base loaded, retrieval indexed, no fatal issues. Use for readiness. |
| `GET /api/v1/admin/health` | Full diagnostic: knowledge stats, retrieval config, LLM availability, storage persistence |

`/ready` returns not-ready when the knowledge index is empty. That is deliberate: a
container with an empty index answers every request with "unsupported", which looks
like a content problem and is actually an infrastructure one.

---

## Metrics worth alerting on

| Signal | Why | Suggested alert |
|---|---|---|
| `UNSUPPORTED` share of verdicts | The most sensitive indicator of knowledge-base decay | > 40% for a dealership over 24h |
| `NEEDS_HUMAN_REVIEW` share | Adjudicator unavailable, or confidence floor too high | Sudden step change |
| Median run duration | Adjudicator latency or a runaway document | p95 > 5 min |
| Verification failure rate | Real errors | > 1% over 1h |
| Knowledge fatal issues | A bad file is silently removing evidence | Any, immediately |
| Cross-tenant denials | Misconfigured scopes — or something worse | Any, immediately |
| Reports approved with blockers | Should be structurally impossible | Any, immediately — this is a bug or a bypass |

The last one deserves emphasis: the API refuses that transition, so a non-zero count
means either a defect or a direct database write.

---

## Runbooks

### Everything is suddenly UNSUPPORTED

Almost always the knowledge index, not the content.

```bash
curl -s localhost:8000/ready | jq                                  # knowledge_records > 0?
curl -s localhost:8000/api/v1/admin/knowledge/issues -H "authorization: Bearer $T" | jq
docker compose exec api python -m scripts.validate_knowledge
docker compose exec api python -m scripts.reindex_knowledge
```

A malformed YAML file does not crash anything — it drops its records from the index.
That is why validation belongs in CI.

### Everything is suddenly NEEDS_HUMAN_REVIEW

Check `/api/v1/admin/health` → `llm.primary_available`. When the adjudicator is
unreachable, claims the deterministic path cannot decide are escalated rather than
guessed. Verify the API key and outbound egress. The engine is behaving correctly; it
is the dependency that is down.

### A verification run is stuck

```bash
curl -s localhost:8000/api/v1/verification/runs/$RUN -H "authorization: Bearer $T" | jq
docker compose logs --tail=200 worker
```

`stage_detail` names the current stage and claim count. A run stuck in `VERIFYING` on a
large document is usually adjudicator latency; one stuck in `INGESTING` is usually a
URL fetch or a Playwright timeout.

### Restoring a report exactly as it was

Reports are immutable snapshots. `GET /reports/{id}/payload` returns the archived JSON
regardless of how the knowledge base has changed since. Never regenerate a report to
"refresh" it — re-run verification, which creates a new version and preserves both.

---

## Backup and retention

| Data | Where | Backup | Suggested retention |
|---|---|---|---|
| Knowledge base | git | The repository | Forever, versioned |
| Reports and verdicts | Postgres | Nightly `pg_dump` | 7 years (advertising substantiation) |
| Audit log | Postgres | Nightly, WORM if available | 7 years |
| Vectors | Postgres | **Not backed up** — rebuild with `reindex_knowledge` | n/a |
| Uploaded documents | S3 | Bucket versioning | Per client contract |

Point-in-time recovery matters most for reports: they are the evidence that a claim was
checked before publication, which is exactly what a regulator or a client would ask for.

---

## Security notes

- The container ingests untrusted marketing content and runs as a non-root user.
- URL ingestion fetches arbitrary URLs. In production, egress-restrict the api and
  worker containers, or run fetching through a dedicated proxy — this is an SSRF
  surface by design.
- JWTs are stateless; there is no server-side revocation. Keep access-token TTL short
  (30 minutes default). If you need immediate revocation, add a denylist keyed on the
  `jti` claim, which is already issued.
- Passwords use scrypt where available and PBKDF2-HMAC-SHA256 (600k iterations)
  otherwise; the scheme and its parameters are embedded in each stored hash, so they
  can be raised later without invalidating existing accounts.
- The audit log records denials as well as successes. A log containing only successes
  cannot answer "who tried?".
- Prompts and adjudication payloads contain client content. If your agreements
  restrict where client data may be processed, review the LLM provider's region and
  retention terms before enabling the adjudicator.

---

## Upgrading

```bash
git pull
docker compose build
docker compose exec api alembic upgrade head
docker compose exec api python -m scripts.reindex_knowledge   # if scoring or the indexer changed
docker compose up -d
```

**Verdicts are not portable across engine versions.** Every report records
`engine_version`; when scoring or policy changes, historical reports keep their
original numbers and new runs use the new ones. Do not backfill — a report's score is a
statement about what the engine knew and how it judged at that moment.
