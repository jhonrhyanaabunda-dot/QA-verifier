"""RAG Retrieval Engine — public entry point.

Finds the trusted-source records that could settle a claim, using hybrid search:

    score = w_vector · cosine(query, record) + w_lexical · bm25(query, record)

plus deterministic boosts for exact vehicle match and category fitness. Hybrid is not
decoration here: the lexical channel is what pins exact figures and part names, the
vector channel is what finds a record phrased differently from the claim, and
automotive content needs both in the same result set.

**Tenancy is enforced before ranking, not after.** The candidate set is computed from
the `TenantScope` and passed into both channels as an allowlist, so a record belonging
to another dealership is never scored and cannot appear at any rank.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional, Sequence

from app.domain.enums import ClaimCategory, ClaimFamily
from app.domain.models import Claim, Evidence, TenantScope
from app.modules.knowledge.records import KnowledgeRecord
from app.modules.knowledge.repository import KnowledgeRepository
from app.modules.retrieval.embeddings import EmbeddingProvider
from app.modules.retrieval.lexical import BM25Index
from app.modules.retrieval.vector_store import InMemoryVectorStore, VectorStore

logger = logging.getLogger(__name__)

#: Multiplicative boosts applied after fusion.
_EXACT_VEHICLE_BOOST = 1.35
_MODEL_MATCH_BOOST = 1.12
_CATEGORY_MATCH_BOOST = 1.20
_WRONG_YEAR_PENALTY = 0.55

#: Collections searched first for each claim family. Empty means "search everything".
_FAMILY_COLLECTIONS: dict[ClaimFamily, tuple[str, ...]] = {
    ClaimFamily.VEHICLE: ("oem.spec", "oem.warranty", "client.package", "client.inventory"),
    ClaimFamily.COMMERCIAL: (
        "client.lease_offer",
        "client.finance_offer",
        "client.inventory",
        "client.package",
        "oem.spec.starting_msrp",
        "disclaimer",
    ),
    ClaimFamily.DEALER: (
        "client.identity",
        "client.address",
        "client.phone",
        "client.hours",
        "client.department",
        "client.inventory",
    ),
    ClaimFamily.EDITORIAL: (),
}


@dataclass
class RetrievalHit:
    record: KnowledgeRecord
    score: float
    vector_score: float
    lexical_score: float

    def to_evidence(self) -> Evidence:
        return self.record.to_evidence(retrieval_score=self.score)


class RetrievalService:
    """Hybrid, tenant-scoped evidence retrieval."""

    def __init__(
        self,
        *,
        repository: KnowledgeRepository,
        embedder: EmbeddingProvider,
        vector_store: Optional[VectorStore] = None,
        vector_weight: float = 0.6,
        top_k: int = 8,
        min_score: float = 0.25,
    ) -> None:
        self._repository = repository
        self._embedder = embedder
        self._vector_store = vector_store or InMemoryVectorStore()
        self._vector_weight = max(0.0, min(1.0, vector_weight))
        self._lexical_weight = 1.0 - self._vector_weight
        self._top_k = top_k
        self._min_score = min_score

        self._records: dict[str, KnowledgeRecord] = {}
        self._bm25: Optional[BM25Index] = None
        self._indexed = False

    # -- indexing ----------------------------------------------------------

    def index(self, records: Optional[Sequence[KnowledgeRecord]] = None) -> int:
        """Build both channels over the knowledge base. Idempotent."""
        if records is None:
            records = self._repository.knowledge_base.records

        self._records = {r.id: r for r in records}
        searchable = [(r.id, f"{r.title}. {r.text}") for r in records]

        self._bm25 = BM25Index(searchable)
        self._vector_store.clear()
        self._vector_store.upsert(
            [
                (
                    record.id,
                    self._embedder.embed(f"{record.title}. {record.text}"),
                    {
                        "tenant": record.tenant,
                        "brand": record.brand,
                        "collection": record.collection,
                        "vehicle_key": record.vehicle_key,
                    },
                )
                for record in records
            ]
        )
        self._indexed = True
        logger.info("Indexed %d knowledge record(s) into both retrieval channels.", len(records))
        return len(records)

    @property
    def is_indexed(self) -> bool:
        return self._indexed

    # -- retrieval ---------------------------------------------------------

    def retrieve(
        self, claim: Claim, scope: TenantScope, *, top_k: Optional[int] = None
    ) -> list[RetrievalHit]:
        """Evidence candidates for one claim, best first.

        Returns an empty list when nothing in scope addresses the claim. That empty
        list is a meaningful result, not a failure: the verification policy turns it
        into `UNSUPPORTED` with a named evidence gap.
        """
        if not self._indexed:
            self.index()

        limit = top_k or self._top_k
        candidates = self._candidate_ids(claim, scope)
        if not candidates:
            logger.debug("No in-scope records for claim %s (%s)", claim.id, claim.category)
            return []

        query = self._build_query(claim)

        vector_scores: dict[str, float] = {}
        if self._vector_weight > 0:
            query_vector = self._embedder.embed(query)
            vector_scores = dict(
                self._vector_store.search(
                    query_vector, top_k=limit * 4, candidates=candidates
                )
            )

        lexical_scores: dict[str, float] = {}
        if self._lexical_weight > 0 and self._bm25 is not None:
            lexical_scores = dict(
                self._bm25.search(query, top_k=limit * 4, candidates=candidates)
            )

        hits: list[RetrievalHit] = []
        for record_id in set(vector_scores) | set(lexical_scores):
            record = self._records.get(record_id)
            if record is None:
                continue
            vector = vector_scores.get(record_id, 0.0)
            lexical = lexical_scores.get(record_id, 0.0)
            fused = self._vector_weight * vector + self._lexical_weight * lexical
            fused *= self._boost(record, claim)
            hits.append(
                RetrievalHit(
                    record=record,
                    score=round(min(1.0, fused), 6),
                    vector_score=round(vector, 6),
                    lexical_score=round(lexical, 6),
                )
            )

        hits.sort(key=lambda h: h.score, reverse=True)
        kept = [h for h in hits if h.score >= self._min_score][:limit]

        # A claim naming a vehicle we hold specs for should never come back empty just
        # because the phrasing scored below threshold — surface the best near-miss so
        # the adjudicator can say "this evidence is about a different trim" rather
        # than the engine reporting "no evidence exists".
        if not kept and hits and claim.vehicle and claim.vehicle.is_resolvable:
            kept = hits[:1]

        return kept

    def retrieve_evidence(
        self, claim: Claim, scope: TenantScope, *, top_k: Optional[int] = None
    ) -> list[Evidence]:
        return [hit.to_evidence() for hit in self.retrieve(claim, scope, top_k=top_k)]

    # -- internals ---------------------------------------------------------

    def _candidate_ids(self, claim: Claim, scope: TenantScope) -> list[str]:
        """Ids this scope may see, narrowed to the claim's family collections.

        Tenancy is a hard filter; the claim *category* deliberately is not. Category
        is a classifier guess, and gating retrieval on a guess is how a safety claim
        ends up compared against a torque record: the right evidence exists but was
        filtered out before ranking. Narrowing to the family's collections keeps the
        candidate set focused, and category fitness is applied as a ranking boost
        where a wrong guess costs position rather than the whole result.
        """
        preferred = _FAMILY_COLLECTIONS.get(claim.category.family, ())
        if preferred:
            narrowed = self._repository.records_in_scope(scope, collections=preferred)
            if narrowed:
                return [r.id for r in narrowed]

        return [r.id for r in self._repository.records_in_scope(scope)]

    @staticmethod
    def _build_query(claim: Claim) -> str:
        """Enrich the query with the claim's structured signals.

        Appending the canonical attribute names and the vehicle key gives the lexical
        channel the exact tokens the indexed record text was built from — the record
        for horsepower literally contains the word "horsepower" and the vehicle key.
        """
        parts = [claim.text]
        if claim.vehicle and claim.vehicle.key:
            parts.append(claim.vehicle.key)
        for numeric in claim.numerics:
            parts.append(numeric.attribute.replace("_", " "))
            parts.append(numeric.raw)
        parts.append(claim.category.value.replace("_", " ").lower())
        return " ".join(parts)

    @staticmethod
    def _boost(record: KnowledgeRecord, claim: Claim) -> float:
        factor = 1.0

        if claim.vehicle and record.vehicle_key:
            record_key = record.vehicle_key.lower()
            claim_model = (claim.vehicle.model or "").lower()
            claim_make = (claim.vehicle.make or "").lower()

            if claim.vehicle.key and record_key == claim.vehicle.key.lower():
                factor *= _EXACT_VEHICLE_BOOST
            elif claim_model and claim_model in record_key and claim_make in record_key:
                factor *= _MODEL_MATCH_BOOST
                # Same model, different year: usually the wrong evidence, but keep it
                # visible so the adjudicator can report OUTDATED rather than silence.
                if claim.vehicle.year and str(claim.vehicle.year) not in record_key:
                    factor *= _WRONG_YEAR_PENALTY

        if record.categories and claim.category in record.categories:
            factor *= _CATEGORY_MATCH_BOOST

        return factor

    # -- diagnostics -------------------------------------------------------

    def stats(self) -> dict[str, object]:
        return {
            "indexed_records": len(self._records),
            "vector_store": len(self._vector_store),
            "lexical_index": len(self._bm25) if self._bm25 else 0,
            "vector_weight": self._vector_weight,
            "lexical_weight": self._lexical_weight,
            "top_k": self._top_k,
            "min_score": self._min_score,
        }
