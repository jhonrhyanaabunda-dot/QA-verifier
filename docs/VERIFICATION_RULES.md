# Verification rules

The complete decision logic. Everything here is enforced in code; nothing depends on a
model following instructions.

---

## 1. Verification statuses

| Status | Meaning | Requirements enforced by the model validator |
|---|---|---|
| `VERIFIED` | A trusted-source record directly entails the claim | **≥1 evidence record.** Constructing one without evidence raises. |
| `FALSE` | A trusted-source record directly contradicts the claim | **A recommended correction**, drawn from the contradicting record. |
| `UNSUPPORTED` | No record in scope addresses the claim | **A named evidence gap** — what would settle it. |
| `AMBIGUOUS` | Evidence is partial, conditional, or applies to a different trim/configuration | Explanation must say which distinction is unresolved. |
| `OUTDATED` | True for a prior model year, generation, or a closed offer window | — |
| `NEEDS_HUMAN_REVIEW` | Confidence or source trust insufficient; or adjudicators disagree | — |

Every status carries a substantive `explanation`. A verdict whose explanation is
"Correct", "Incorrect", "True", "False", "OK", or "N/A" fails validation and cannot be
constructed. That is the enforcement of *never return only "Correct" or "Incorrect"*.

`is_blocking` is true for `FALSE`, `UNSUPPORTED`, `OUTDATED`, and
`NEEDS_HUMAN_REVIEW`.

---

## 2. The six policy gates

Applied in order by `VerificationPolicy.finalize`. Each can only make a verdict *more*
conservative. Every gate that fires appends a note to `verdict.policy_notes`, so a
report explains its own downgrades.

### Gate 1 — No evidence ⇒ never VERIFIED

An empty evidence set forces `UNSUPPORTED`, regardless of what the adjudicator
proposed, with confidence pinned to `0.0` and the missing evidence enumerated.

This is the platform's core promise. If you change one thing in this repository, do not
change this.

### Gate 2 — Trust ceiling

Evidence whose `trust_level` does not permit substantiation caps the verdict at
`NEEDS_HUMAN_REVIEW`:

| `trust_level` | May substantiate | Confidence ceiling |
|---|---|---|
| `oem_official` | yes | 1.00 |
| `oem_press` | yes | 0.95 |
| `client_verified` | yes | 0.95 |
| `client_supplied` | **no** | 0.70 |
| `sample_unverified` | **no** | 0.50 |

The distinction that matters: a record can live in the OEM specification *collection*
while still being unverified seed data. Collection describes where a fact came from;
trust level describes whether anyone vouched for it.

### Gate 3 — Effective dating

For `LEASE_OFFER`, `FINANCE_OFFER`, `PRICING`, and `AVAILABILITY`: if every dated
supporting record falls outside its validity window on the review date, the verdict
becomes `OUTDATED` with a correction pointing at the current offer.

An expired lease payment is an advertising compliance failure, not a freshness issue —
a customer can arrive expecting terms the dealership cannot honour.

### Gate 4 — Model-year currency

A vehicle-family claim about a model year more than one year behind
`ATE_CURRENT_MODEL_YEAR` becomes `OUTDATED` even when the figures matched that year's
records.

### Gate 5 — Confidence floor

A `VERIFIED` verdict below `ATE_VERIFY_MIN_CONFIDENCE` (default `0.70`) is downgraded
to `NEEDS_HUMAN_REVIEW`.

### Gate 6 — Justification completeness

`FALSE` without a correction: the policy first tries to derive one from the
contradicting record's own value; if it cannot, the verdict becomes
`NEEDS_HUMAN_REVIEW`. `UNSUPPORTED` without a named gap gets one generated from the
claim's category and the dealership's declared intake gaps.

---

## 3. Confidence

Computed in code (`domain/scoring.py`), never taken from a model.

```
evidence_strength = max over evidence of ( retrieval_score × source_tier_weight )
corroboration     = 1 + 0.05 × (distinct source types − 1),  capped at 1.15
recency           = 1.00  if inside an explicit effective window
                    0.35  if outside one
                    max(0.85, 0.5^(age_days / 730))  if only a publication date
                    0.92  if undated

raw        = 0.55 × adjudicator_confidence + 0.45 × evidence_strength
confidence = clamp( raw × corroboration × recency , 0 , trust_ceiling )
```

With no evidence, confidence is `0.0` — the engine has no basis for confidence in a
claim it could not look up.

Two details worth understanding:

- **`max`, not mean, for evidence strength.** One exact hit on an official spec record
  is worth more than several loose matches; averaging would punish it.
- **Corroboration counts *distinct source types*.** Five records from the same spec
  sheet are one confirmation, not five.
- **Publication dates decay slowly (2-year half-life, floor 0.85).** A specification
  does not become less true in June than it was in January. Genuinely time-bound
  records carry explicit effective windows and are handled far more strictly.

### Source precedence

Mirrors the mandated hierarchy. Lower `priority` wins when reporting the trusted source.

| Source | Priority | Tier weight |
|---|---|---|
| Client knowledge base | 1 | 1.00 |
| Official OEM specification | 2 | 1.00 |
| Official OEM press release | 3 | 0.95 |
| Official OEM media resource | 4 | 0.90 |
| Internal QA rule | 5 | 0.85 |
| Internal style guide | 6 | 0.80 |

---

## 4. Severity

Baseline severity is a property of the claim category — how damaging is it if this
turns out wrong?

| Severity | Categories |
|---|---|
| `CRITICAL` | Fuel economy, towing, safety, warranty, pricing, lease offer, finance offer, contact information, legal statement |
| `HIGH` | Vehicle specification, engine, horsepower, torque, drivetrain, dealer information, business hours, availability, marketing claim, comparison |
| `MEDIUM` | Transmission, dimensions, technology |
| `LOW` | Interior, exterior |

Some of these are worth justifying. **Fuel economy is critical** because EPA figures are
regulated and a wrong one is a misrepresentation, not a typo. **Contact information is
critical** because a wrong phone number silently destroys every lead the page
generates. **Towing is critical** because it is a capability claim with physical risk.

Then adjusted by outcome (`resolve_severity`):

- `VERIFIED` → `LOW`
- `FALSE` → one step up
- `AMBIGUOUS` / `NEEDS_HUMAN_REVIEW` → one step down (and a further step for
  high-confidence ambiguity)
- `NEEDS_HUMAN_REVIEW` never lands on `LOW` — a human still has to look at it.

---

## 5. Truth Score

```
verdict_penalty  = Σ severity_weight(v) × status_penalty(v)
finding_penalty  = Σ severity_weight(f)
capacity         = Σ severity_weight(v) + finding_penalty

score = 100 × ( 1 − (verdict_penalty + finding_penalty) / capacity )
```

Severity weights: `CRITICAL 1.00 · HIGH 0.60 · MEDIUM 0.30 · LOW 0.10`.

Status penalties: `VERIFIED 0.00 · AMBIGUOUS 0.35 · NEEDS_HUMAN_REVIEW 0.45 ·
UNSUPPORTED 0.70 · OUTDATED 0.85 · FALSE 1.00`.

**Hard cap:** any unresolved `CRITICAL` blocker caps the score at **59.0**. Without
this, a single false lease payment in a 200-claim page would average away to a
comfortable 96 — which is exactly the failure mode a quality gate exists to prevent.

Normalizing by capacity keeps long documents comparable to short ones.

### Publication recommendation

| Condition | Recommendation |
|---|---|
| Any unresolved critical claim | **DO NOT PUBLISH** |
| Score ≥ 95 | **APPROVED FOR PUBLICATION** |
| Score ≥ 80 | **HOLD FOR SPECIALIST REVIEW** |
| Below 80 | **RETURN TO AUTHOR** |

The approval workflow enforces this independently: `POST /reports/{id}/review` refuses
to move a report to `APPROVED` or `PUBLISHED` while `blocking_count > 0`.

---

## 6. Detectors

### Contradiction

Groups structured numeric assertions by `(make+model, trim, attribute, unit)` —
deliberately **not** by year, because prose drops the year after first mention. Year
compatibility is then checked pairwise: a 2024 figure and a 2026 figure are not a
contradiction, but a year-less figure can conflict with either.

Values within 0.5% are treated as the same figure at different precision.

Also detects mutually exclusive availability language (standard vs optional, in stock
vs sold out) about the same subject.

### Hallucination

Closed-world comparison. Where a specification pack is loaded, the engine knows the
*complete* set of trims, colours, and packages, so an unlisted name is a fabrication
rather than merely unverified. That distinction is the whole point: "unsupported" tells
a writer to find a source; "fabricated" tells them to delete the sentence.

Where the closed world is unknown, the detector stays silent and lets the ordinary
`UNSUPPORTED` path handle it.

Kinds: nonexistent feature, invalid colour, wrong trim name, incorrect specification,
fabricated package, invented award, false pricing, fake capability.

Award claims are `CRITICAL` and treated as invented unless a dated record substantiates
them — they are easy to write, sound authoritative, and are legally sensitive.

### Outdated content

Stale model years (escalated when paired with "all-new"/"latest" language), expired
offers, discontinued models, and superseded product names from the OEM terminology pack.

### Marketing claims

Superlatives (`best-in-class`, `most reliable`, `safest`, `#1`, `guaranteed`, …) and
comparative constructions. Each finding names the *specific* substantiation that would
be required, and proposes replacing the superlative with the verifiable figure
underneath it. Also enforces client-prohibited language and style-guide bans.

### OEM compliance and QA rules

Official naming and trademark usage from the brand terminology pack, with trademark
symbols stripped for matching so correct copy without a `®` is not flagged.

QA rules are declarative YAML: `trigger` arms the rule, then `requires` must be present
or `forbids` must be absent, optionally scoped to content types. Adding a rule is a
data change.

---

## 7. Cross-validation

When `ATE_SECONDARY_VALIDATION_ENABLED=true`, `CRITICAL` and `HIGH` claims that
resolved to `VERIFIED` or `FALSE` are re-adjudicated by an independent provider over
the same evidence.

Agreement adds a policy note. **Disagreement forces `NEEDS_HUMAN_REVIEW`** and caps
confidence at 0.5 — two competent judges disagreeing about the same evidence is
precisely the case a specialist should see, not one an averaging rule should paper
over.

---

## 8. Tuning

| Setting | Default | Effect |
|---|---|---|
| `ATE_VERIFY_MIN_CONFIDENCE` | `0.70` | Gate 5 threshold |
| `ATE_CURRENT_MODEL_YEAR` | `2026` | Gate 4 reference |
| `ATE_RETRIEVAL_TOP_K` | `8` | Evidence records per claim |
| `ATE_RETRIEVAL_MIN_SCORE` | `0.25` | Relevance floor |
| `ATE_HYBRID_VECTOR_WEIGHT` | `0.6` | Vector vs lexical balance |
| `ATE_CLAUDE_EFFORT` | `high` | Adjudicator reasoning depth |

Raising the confidence floor increases `NEEDS_HUMAN_REVIEW` volume and decreases the
chance of publishing something wrong. That trade is the whole product; set it where
your specialist capacity actually is.
