# Knowledge base

The knowledge base is the platform. Everything the engine can prove, it proves from
here — so the quality of verification is exactly the quality of this tree.

Adding a dealership or a manufacturer is a **data change**. No application code is
involved.

---

## Layout

```
knowledge/
├── clients/
│   ├── _TEMPLATE.yaml              ← copy this; files starting with "_" are skipped
│   └── <dealer-slug>.yaml          → ClientProfile
├── oem/
│   └── <brand>/
│       ├── brand.yaml              → OEMBrandPack   (terminology, warranty, awards)
│       └── specs/
│           └── <year>-<model>.yaml → VehicleSpecPack
├── qa_rules/
│   └── <pack>.yaml                 → QARulePack
└── style_guides/
    └── <pack>.yaml                 → StyleGuidePack
```

Brands are discovered from the directory listing under `oem/`. The make/model/trim
vocabulary the claim extractor uses is built from the tree at runtime, which is why
adding a manufacturer needs no pattern change anywhere in the code.

Schemas: `backend/app/modules/knowledge/schema.py`.

---

## Trust levels

The single most consequential field in the entire tree. It determines both the ceiling
on any verdict a record can support and the ceiling on reported confidence.

| `trust_level` | Use for | Max verdict | Confidence ceiling |
|---|---|---|---|
| `oem_official` | Ingested from an official manufacturer specification feed | `VERIFIED` | 1.00 |
| `oem_press` | Official press release or media site | `VERIFIED` | 0.95 |
| `client_verified` | Supplied by the client **and signed off** | `VERIFIED` | 0.95 |
| `client_supplied` | Supplied by the client, not yet signed off | `NEEDS_HUMAN_REVIEW` | 0.70 |
| `sample_unverified` | Seed or demo data | `NEEDS_HUMAN_REVIEW` | 0.50 |

`client_verified` additionally requires a `verified_by` — a record cannot claim
sign-off without naming who signed off. The schema enforces this.

**Set this honestly.** Marking seed data `oem_official` to make a demo look better
removes the only mechanism that stops the platform substantiating claims from data
nobody checked.

---

## What ships in this repository

| Path | Status |
|---|---|
| `clients/*.yaml` (11 files) | **Structural only.** Name, brand, group, and the city/state stated in the dealership's own trading name. Everything else is `null` and listed in `intake_gaps`. |
| `oem/*/brand.yaml` (7 brands) | Publicly used product names transcribed for terminology checking, at `sample_unverified`. Usable for compliance findings; **not** usable as substantiation. |
| `oem/toyota/specs/2026-camry.yaml`, `oem/subaru/specs/2026-crosstrek.yaml` | **Illustrative placeholders.** Marked `sample_unverified`. Do not cite. |
| `qa_rules/agency-global.yaml` | Real, usable rule pack derived from FTC advertising guidance. |
| `style_guides/agency-house-style.yaml` | Real, usable style guide. |

The seeded dealer profiles are deliberately empty rather than plausibly filled. An
empty field produces *"cannot be verified — the dealer's phone number is not in the
knowledge base"*, which is correct and actionable. A guessed field produces a confident
wrong answer, which is the exact failure this platform exists to prevent.

`backend/tests/fixtures/knowledge/` holds a complete **fictional** world (Aurora Motors
/ Example Motors) used by the demo and the test suite, so the full pipeline can be
exercised end to end without asserting anything about a real business.

---

## Adding a dealership

```bash
cp knowledge/clients/_TEMPLATE.yaml knowledge/clients/new-dealer.yaml
$EDITOR knowledge/clients/new-dealer.yaml

cd backend
python -m scripts.validate_knowledge     # schema check
python -m scripts.reindex_knowledge      # load into pgvector
```

Or, with the stack running: `POST /api/v1/admin/knowledge/reindex` rebuilds in place,
so a corrected file is live on the next verification without a restart.

### Rules that matter

- **`slug` is permanent.** It appears in report locators and audit records; renaming it
  breaks historical traceability.
- **One franchise per profile.** A rooftop selling two brands gets two profiles. The
  engine refuses to check content against a brand outside the scope.
- **Every gap goes in `intake_gaps`.** These strings are surfaced verbatim inside
  `UNSUPPORTED` verdicts, which is what makes them actionable.
- **Offers need effective windows.** Without `effective.start`/`end`, Gate 3 cannot fire
  and an expired offer will verify.
- **Inventory needs `as_of`.** Inventory truth decays in hours.

---

## Adding a manufacturer

```bash
mkdir -p knowledge/oem/genesis/specs
$EDITOR knowledge/oem/genesis/brand.yaml            # terminology, warranty, awards
$EDITOR knowledge/oem/genesis/specs/2026-gv70.yaml  # per-trim specifications

cd backend && python -m scripts.validate_knowledge && python -m scripts.reindex_knowledge
```

A spec pack's `make` must match its directory, or the loader rejects it — a spec filed
under the wrong brand would be reachable by the wrong dealerships.

### Specification packs

Populate every trim. Trim-level differences are the single largest source of
almost-right automotive content: the LE and the XSE genuinely have different
horsepower, and a claim checked against the wrong column gets a confidently wrong
verdict.

Each `SpecValue` carries its own `unit`, an optional `note` (use it for "EPA-estimated,
FWD" and "when properly equipped"), and an optional `source`. Per-attribute provenance
matters: a sheet can be official for horsepower and provisional for towing, and the
engine must not launder the former's authority onto the latter.

Populate `exterior_colors`, `packages`, and the trim list completely. The hallucination
detector treats these as **closed worlds** — an unlisted colour is reported as
fabricated. An incomplete list produces false accusations, which erodes trust in the
detector faster than missing one real fabrication.

---

## Writing QA rules

Rules are declarative and live in YAML:

```yaml
- id: "disclaimer-monthly-payment"
  description: "Any advertised monthly payment must carry a disclaimer."
  severity: "CRITICAL"                 # CRITICAL | HIGH | MEDIUM | LOW
  applies_to_content_types: []         # empty = all content types
  trigger: "(?i)\\$\\s*\\d[\\d,]*\\s*(?:per\\s*month|/\\s*mo\\b)"
  requires: "(?i)(tax,?\\s*title|excludes tax|approved credit)"
  recommendation: "Add the client's approved lease disclaimer after the payment."
```

`trigger` arms the rule against the whole document. It then fires when `requires` is
**absent** or `forbids` is **present**. A rule must define at least one of the two.

Client rules (`ClientProfile.qa_rules`) override agency rules with the same `id`.

---

## Intake workflow

1. **Collect** — address, phone numbers by department, hours, website.
2. **Connect feeds** — inventory (DMS export), lease and finance offers (regional offer
   sheet), each with dates.
3. **Capture brand policy** — approved marketing language, prohibited language, required
   disclaimers, approved CTAs, style guide.
4. **Sign off** — set `trust_level: client_verified` and record `verified_by` /
   `verified_at`.
5. **Empty `intake_gaps`** and set `status: active`.
6. **Validate and reindex.**

Until step 4, the dealership's records are `client_supplied` and cap verdicts at
`NEEDS_HUMAN_REVIEW`. That is the intended behaviour, not a bug — unreviewed client
data should not silently substantiate published claims.

---

## Operating notes

**Freshness.** Offers and inventory are the fastest-decaying records in the tree.
Re-index on the cadence the client's offer sheet changes (typically monthly) and
re-export inventory at least daily. An expired offer that still verifies is worse than
no offer record at all.

**Validation in CI.** Run `python -m scripts.validate_knowledge` on every change to
`knowledge/`. A malformed file does not crash anything — it silently removes evidence,
which makes correct content report as unverifiable. That is a much more expensive bug
to find from a report a week later.

**Duplicate record ids** are reported as warnings by the loader. They usually mean two
files describe the same fact, which makes reports cite whichever won.
