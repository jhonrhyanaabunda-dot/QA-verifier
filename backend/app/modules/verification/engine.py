"""Truth Verification Engine — public entry point.

Resolves one claim at a time through a fixed chain:

    retrieve evidence  →  adjudicate  →  apply policy gates  →  Verdict

Adjudicators are tried in order and the first non-`None` proposal wins. The
deterministic adjudicator runs first because exact structured comparison is strictly
better than model judgement when it applies: it is free, instant, reproducible, and
incapable of inventing a figure. The model handles what is genuinely linguistic.

Optional secondary validation re-checks high-severity claims with an independent
provider. Disagreement never gets averaged away — it forces `NEEDS_HUMAN_REVIEW`,
because two competent judges disagreeing is exactly the case a specialist should see.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date
from typing import Callable, Optional, Sequence

from app.core.clock import Clock, SystemClock
from app.domain.enums import Severity, VerificationStatus
from app.domain.models import Claim, Evidence, TenantScope, Verdict
from app.modules.retrieval.service import RetrievalService
from app.modules.verification.adjudicator import (
    Adjudicator,
    AdjudicationProposal,
    DeterministicAdjudicator,
    LLMAdjudicator,
)
from app.modules.verification.policy import VerificationPolicy

logger = logging.getLogger(__name__)

#: Only these severities justify the cost of a second, independent opinion.
_CROSS_CHECK_SEVERITIES = {Severity.CRITICAL, Severity.HIGH}

#: Concurrent adjudications. Chosen against the provider's rate limit rather than CPU
#: count: each worker is blocked on network I/O, not computing. Raising this beyond the
#: account's concurrency allowance converts latency wins into 429s.
DEFAULT_MAX_WORKERS = 8

ProgressCallback = Callable[[int, int, Verdict], None]


@dataclass
class VerificationOutcome:
    """Verdicts plus the evidence map the report and UI need."""

    verdicts: list[Verdict] = field(default_factory=list)
    evidence_by_claim: dict[str, list[Evidence]] = field(default_factory=dict)
    degradations: list[str] = field(default_factory=list)

    def verdict_for(self, claim_id: str) -> Optional[Verdict]:
        return next((v for v in self.verdicts if v.claim_id == claim_id), None)


class VerificationEngine:
    """Verifies claims against trusted sources."""

    def __init__(
        self,
        *,
        retrieval: RetrievalService,
        policy: VerificationPolicy,
        adjudicators: Optional[Sequence[Adjudicator]] = None,
        secondary: Optional[Adjudicator] = None,
        clock: Optional[Clock] = None,
        max_workers: int = DEFAULT_MAX_WORKERS,
    ) -> None:
        self._retrieval = retrieval
        self._policy = policy
        self._adjudicators = list(adjudicators) if adjudicators else [DeterministicAdjudicator()]
        self._secondary = secondary
        self._clock = clock or SystemClock()
        self._max_workers = max(1, max_workers)

    # -- public ------------------------------------------------------------

    def verify_claim(
        self, claim: Claim, scope: TenantScope, *, as_of: Optional[date] = None
    ) -> Verdict:
        """Resolve a single claim to a fully justified verdict."""
        when = as_of or self._clock.today()
        evidence = self._retrieval.retrieve_evidence(claim, scope)

        proposal = self._propose(claim=claim, evidence=evidence, scope=scope, as_of=when)
        verdict = self._policy.finalize(
            claim=claim, evidence=evidence, proposal=proposal, scope=scope, as_of=when
        )

        if self._should_cross_check(verdict):
            verdict = self._cross_check(
                verdict=verdict, claim=claim, evidence=evidence, scope=scope, as_of=when
            )

        return verdict

    def verify_all(
        self,
        claims: Sequence[Claim],
        scope: TenantScope,
        *,
        as_of: Optional[date] = None,
        on_progress: Optional[ProgressCallback] = None,
    ) -> VerificationOutcome:
        """Resolve every claim in a document.

        Claims are independent — each is retrieved and adjudicated against the same
        immutable knowledge base with no shared mutable state — so they are processed
        concurrently. This is not a micro-optimisation: with an LLM adjudicator a
        claim costs seconds, and a 60-claim page done serially exceeds every
        serverless execution limit. Bounded concurrency turns that into one round
        trip's latency plus change.

        Results are reassembled in the original claim order regardless of completion
        order, so a report reads in document order and two runs over the same input
        produce byte-identical output.
        """
        when = as_of or self._clock.today()
        outcome = VerificationOutcome()
        total = len(claims)
        if total == 0:
            return outcome

        verdicts: list[Optional[Verdict]] = [None] * total
        completed = 0

        def resolve(index: int, claim: Claim) -> tuple[int, Verdict, Optional[str]]:
            try:
                return index, self.verify_claim(claim, scope, as_of=when), None
            except Exception as exc:  # noqa: BLE001
                # One bad claim must never sink an entire review. Record it as a
                # claim a human has to look at and carry on.
                logger.exception("Verification failed for claim %s", claim.id)
                note = (
                    f"Claim '{claim.text[:60]}…' could not be verified automatically "
                    f"({exc.__class__.__name__}); routed to human review."
                )
                return index, self._failure_verdict(claim, exc), note

        workers = min(self._max_workers, total)
        if workers <= 1:
            results = [resolve(i, c) for i, c in enumerate(claims)]
        else:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ate-verify") as pool:
                futures = [pool.submit(resolve, i, c) for i, c in enumerate(claims)]
                results = []
                for future in as_completed(futures):
                    result = future.result()
                    results.append(result)
                    completed += 1
                    if on_progress is not None:
                        on_progress(completed, total, result[1])

        for index, verdict, note in results:
            verdicts[index] = verdict
            if note:
                outcome.degradations.append(note)

        if workers <= 1 and on_progress is not None:
            for position, verdict in enumerate(verdicts, start=1):
                if verdict is not None:
                    on_progress(position, total, verdict)

        for claim, verdict in zip(claims, verdicts):
            assert verdict is not None  # every index is filled by construction
            outcome.verdicts.append(verdict)
            outcome.evidence_by_claim[claim.id] = list(verdict.evidence)

        logger.info(
            "Verified %d claim(s) across %d worker(s): %s",
            total,
            workers,
            {s.value: sum(1 for v in outcome.verdicts if v.status is s) for s in VerificationStatus},
        )
        return outcome

    # -- internals ---------------------------------------------------------

    def _propose(
        self,
        *,
        claim: Claim,
        evidence: Sequence[Evidence],
        scope: TenantScope,
        as_of: date,
    ) -> AdjudicationProposal:
        for adjudicator in self._adjudicators:
            proposal = adjudicator.adjudicate(
                claim=claim, evidence=evidence, scope=scope, as_of=as_of
            )
            if proposal is not None:
                return proposal

        # Every adjudicator declined. With evidence in hand but nothing able to reason
        # over it, a human decides — the engine does not.
        return AdjudicationProposal(
            status=VerificationStatus.NEEDS_HUMAN_REVIEW,
            confidence=0.0,
            explanation=(
                "Evidence was retrieved but no adjudicator could decide this claim: the "
                "deterministic path found no structured value to compare, and no language "
                "model is configured. A specialist must read the evidence and decide."
            ),
            adjudicator="none",
        )

    def _should_cross_check(self, verdict: Verdict) -> bool:
        if self._secondary is None:
            return False
        if verdict.severity not in _CROSS_CHECK_SEVERITIES:
            return False
        # Only decisive verdicts are worth a second opinion; UNSUPPORTED is already
        # the conservative answer and cannot be made safer by re-asking.
        return verdict.status in (VerificationStatus.VERIFIED, VerificationStatus.FALSE)

    def _cross_check(
        self,
        *,
        verdict: Verdict,
        claim: Claim,
        evidence: Sequence[Evidence],
        scope: TenantScope,
        as_of: date,
    ) -> Verdict:
        assert self._secondary is not None
        try:
            second = self._secondary.adjudicate(
                claim=claim, evidence=evidence, scope=scope, as_of=as_of
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Secondary validation failed for claim %s: %s", claim.id, exc)
            return verdict

        if second is None or second.status is verdict.status:
            if second is not None:
                return verdict.model_copy(
                    update={
                        "policy_notes": [
                            *verdict.policy_notes,
                            f"Secondary validator ({second.adjudicator}) agreed: "
                            f"{second.status.value}.",
                        ]
                    }
                )
            return verdict

        logger.info(
            "Adjudicators disagree on claim %s: %s vs %s",
            claim.id,
            verdict.status.value,
            second.status.value,
        )
        return verdict.model_copy(
            update={
                "status": VerificationStatus.NEEDS_HUMAN_REVIEW,
                "confidence": min(verdict.confidence, 0.5),
                "explanation": (
                    f"{verdict.explanation} A second, independent validator reached a "
                    f"different conclusion ({second.status.value}: {second.explanation}). "
                    "Because two independent judgements over the same evidence disagree, "
                    "this claim is escalated rather than resolved automatically."
                ),
                "policy_notes": [
                    *verdict.policy_notes,
                    f"Cross-check disagreement: primary={verdict.status.value}, "
                    f"secondary={second.status.value}.",
                ],
            }
        )

    @staticmethod
    def _failure_verdict(claim: Claim, exc: Exception) -> Verdict:
        return Verdict(
            claim_id=claim.id,
            claim_text=claim.text,
            claim_locator=claim.locator,
            category=claim.category,
            status=VerificationStatus.NEEDS_HUMAN_REVIEW,
            confidence=0.0,
            severity=(
                Severity.CRITICAL
                if claim.baseline_severity is Severity.CRITICAL
                else Severity.HIGH
            ),
            trusted_source=None,
            evidence=[],
            explanation=(
                "An internal error prevented this claim from being verified "
                f"({exc.__class__.__name__}: {exc}). The engine reports the failure rather "
                "than assuming the claim is acceptable. Review it manually and re-run."
            ),
            missing_evidence=[],
            policy_notes=["Verification raised an exception; failed closed."],
            adjudicator="error",
        )
