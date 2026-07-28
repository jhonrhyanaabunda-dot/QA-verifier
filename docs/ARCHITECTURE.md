# Architecture

## The one idea

Every other decision in this platform follows from a single constraint:

> **A language model may judge evidence. It may never supply facts.**

That is why the pipeline is shaped the way it is. Retrieval happens *before*
adjudication, so the model only ever sees material the knowledge base actually holds.
Scoring is arithmetic over source authority and record trust, not a number the model
reports. And the final gate is a policy layer in Python that can only ever *downgrade*
what an adjudicator proposed — never upgrade it.

If you remove the language model entirely, the platform still verifies content. It
becomes coarser, and it says so in the report. It does not start guessing.

---

## Layers

```
┌──────────────────────────────────────────────────────────────────────┐
│  API (FastAPI)          auth · RBAC · tenancy · error envelope       │
├──────────────────────────────────────────────────────────────────────┤
│  Pipeline               sequencing and progress only                 │
├──────────────────────────────────────────────────────────────────────┤
│  Modules                ingestion · extraction · retrieval ·         │
│                         verification · analysis · evidence ·         │
│                         recommendation · reporting · knowledge ·     │
│                         users · audit · llm                          │
├──────────────────────────────────────────────────────────────────────┤
│  Domain                 enums · models · scoring · text              │
│                         (pure; no I/O, no framework, no network)     │
└──────────────────────────────────────────────────────────────────────┘
```

Dependencies point **downward only**. The domain layer imports nothing from modules;
modules import from domain and from each other only through explicit constructor
arguments. `app/core/di.py` is the single composition root — the one file that decides
which concrete implementation each abstraction gets.

The practical payoff: every module is testable in isolation with a `FrozenClock`, a
stub provider, and a fixture knowledge base, and none of them notices.

---

## The eleven modules

| Module | Path | Responsibility | Extend by |
|---|---|---|---|
| Content Ingestion | `modules/ingestion` | Format detection, parsing, normalization into ordered blocks | Adding a `DocumentParser` |
| Claim Extraction | `modules/extraction` | Sentence segmentation, factuality filtering, classification | Adding a classifier rule or numeric pattern |
| Knowledge Base | `modules/knowledge` | YAML schema, loading, flattening, tenant-scoped access | Adding a YAML file |
| RAG Retrieval | `modules/retrieval` | Hybrid BM25 + vector search, tenancy-enforced | Swapping the embedder or vector store |
| Truth Verification | `modules/verification` | Adjudication and the policy gates | Adding an adjudicator |
| Evidence | `modules/evidence` | Evidence panels, source viewer | — |
| Recommendation | `modules/recommendation` | Consolidated, ordered remediation plan | — |
| Reporting | `modules/reporting` | Report assembly and exports | Adding a `ReportExporter` |
| Analysis | `modules/analysis` | Contradiction, hallucination, outdated, marketing, compliance | Adding a detector |
| User Management | `modules/users` | Accounts, authentication, bootstrap | — |
| Audit | `modules/audit` | Append-only action log, including denials | — |

---

## Data flow

```
raw bytes / text / URL
        │
        ▼
┌───────────────────┐
│ IngestionService  │  format detection → parser → BlockBuilder
└───────────────────┘  NormalizedDocument: ordered blocks, heading trail,
        │              table coordinates, checksum
        ▼
┌───────────────────┐
│ scope_for(dealer) │  ◀── TenantScope constructed FIRST. Nothing downstream
└───────────────────┘      can retrieve, adjudicate, or report without it.
        │
        ▼
┌───────────────────┐
│ ExtractionService │  rules (always) + LLM (when configured), merged & deduped
└───────────────────┘  Claim: text, verbatim, locator, category, vehicle, numerics
        │
        ▼  per claim
┌───────────────────┐
│ RetrievalService  │  candidates = records this scope may see
└───────────────────┘  score = w·cosine + (1−w)·bm25, × vehicle/category boosts
        │
        ▼
┌───────────────────┐
│ Adjudicators      │  deterministic first (exact comparison), then LLM
└───────────────────┘  → AdjudicationProposal  (a suggestion, not a verdict)
        │
        ▼
┌───────────────────┐
│ VerificationPolicy│  six gates. Can only downgrade.
└───────────────────┘  → Verdict (self-justifying; cannot be constructed hollow)
        │
        ▼
┌───────────────────┐
│ AnalysisService   │  cross-claim detectors over the whole document
└───────────────────┘  → Finding[]
        │
        ▼
┌───────────────────┐
│ Recommendation +  │  consolidate → order by cost of being wrong
│ ReportingService  │  → ReportBundle → JSON / CSV / XLSX / PDF
└───────────────────┘
```

---

## Tenancy: how isolation is actually enforced

"Never compare one dealership against another dealership's data" is a structural
property here, not a prompt instruction. Four mechanisms, each independently
sufficient:

1. **`TenantScope` is required.** `KnowledgeRepository.records_in_scope(scope)` is the
   only way to read client records. There is no unscoped accessor.
2. **Records are stamped at index time.** Flattening a client profile sets
   `tenant = <slug>`; flattening an OEM pack sets `tenant = None, brand = <make>`. The
   repository returns only `tenant == scope.dealer_slug`, plus brand-matching and
   global records.
3. **Retrieval receives an allowlist.** Candidate ids are computed from the scope and
   passed into *both* search channels. A foreign record is never scored, so it cannot
   surface at any rank — this is not post-filtering.
4. **Brand lookups raise.** `spec_pack(scope, make="Toyota")` on an Aurora dealer
   raises `CrossTenantAccessError` rather than returning nothing, so the mistake
   appears in logs instead of looking like missing data.

At the API edge, `Principal.dealer_scopes` adds a fifth layer, and every denial is
written to the audit log.

Covered by `tests/test_tenancy.py`.

---

## Why the deterministic path exists

The `DeterministicAdjudicator` runs before the model, and it decides most
specification claims on its own. This is not a fallback:

- **It cannot hallucinate.** `225 == 225` has no failure mode.
- **It is free and instant.** A 200-claim document costs nothing to check.
- **It is reproducible.** The same input yields the same verdict forever, which is what
  makes a report defensible six months later.

The model is reserved for what is genuinely linguistic: conditional phrasing, scope
questions, prose claims with no structured value to compare. When it declines or is
unavailable, claims resolve to `NEEDS_HUMAN_REVIEW` — visibly, in the report — rather
than being guessed.

---

## Extension points

**Add a dealership** → drop a YAML file in `knowledge/clients/`.
**Add a manufacturer** → `mkdir knowledge/oem/<brand>/specs/`. The make/model/trim
vocabulary is built from the tree at runtime (`KnowledgeRepository.vocabulary`), so no
pattern in the code changes.
**Add an ingestion format** → implement `DocumentParser`, register it in
`default_parsers()`.
**Add an export format** → implement `ReportExporter`, register it in
`ReportingService`.
**Add a detector** → construct it in `AnalysisService.__init__` and add a `run(...)`
line. Detector failures are caught and reported as coverage caveats, never fatal.
**Add a QA rule** → a YAML entry with `trigger` + `requires`/`forbids`. No code.
**Swap the embedder or vector store** → implement the protocol, wire it in the
container.

---

## Failure behaviour

The platform is designed to degrade in visible, stated ways rather than fail silently.

| Dependency missing | Behaviour | Where it is disclosed |
|---|---|---|
| `ANTHROPIC_API_KEY` | Deterministic path only; linguistic claims → `NEEDS_HUMAN_REVIEW` | `report.degradations`, `/admin/health` |
| Database | In-memory storage; verification unaffected, history lost | `/admin/health`, admin UI |
| Redis | Worker polls the run store instead of the queue | Worker log |
| `reportlab` | PDF export renders as print-ready HTML | The file itself carries a banner |
| `openpyxl` / PyMuPDF / python-docx | Precise `UnsupportedFormatError` naming the package | API error envelope |
| A knowledge file is malformed | Loud validation failure; the file is not indexed | `/admin/knowledge/issues`, CI |
| One detector raises | That finding class is absent and *says so* | `report.degradations` |
| One claim raises | Routed to human review; the run continues | The verdict itself |

The one thing that is never allowed to degrade is the core invariant: no evidence, no
`VERIFIED`.

---

## Concurrency

Verification is CPU- and network-bound per claim and embarrassingly parallel across
claims, but the current engine processes claims sequentially. That is a deliberate
starting point — deterministic ordering makes reports reproducible and bugs findable.
The parallelization seam is `VerificationEngine.verify_all`, which already takes a
progress callback and has no cross-claim state; adding a bounded worker pool there is
a contained change.

Document-level parallelism is handled by running more workers (`app/workers/runner.py`).
