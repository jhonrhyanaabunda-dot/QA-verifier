"""Vector stores.

Two implementations behind one protocol:

* `InMemoryVectorStore` — exhaustive cosine search. Used for tests, the offline demo,
  and any deployment whose knowledge base fits in memory (which, at a few hundred
  records per dealer, is most of them).
* `PgVectorStore` — Postgres + pgvector for the production index, with tenant and
  brand filters pushed into SQL so isolation is enforced by the database rather than
  by post-filtering in Python.

Both take a candidate id allowlist, which is how `RetrievalService` guarantees a
foreign tenant's record can never be scored, let alone returned.
"""

from __future__ import annotations

import logging
from typing import Any, Iterable, Optional, Protocol, Sequence

from app.core.errors import RetrievalError
from app.modules.retrieval.embeddings import cosine_similarity

logger = logging.getLogger(__name__)


class VectorStore(Protocol):
    """Similarity search over embedded knowledge records."""

    def upsert(self, items: Sequence[tuple[str, list[float], dict[str, Any]]]) -> None: ...

    def search(
        self,
        query_vector: Sequence[float],
        *,
        top_k: int,
        candidates: Optional[Iterable[str]] = None,
    ) -> list[tuple[str, float]]: ...

    def clear(self) -> None: ...

    def __len__(self) -> int: ...


class InMemoryVectorStore:
    """Exhaustive cosine search over an in-process dictionary."""

    def __init__(self) -> None:
        self._vectors: dict[str, list[float]] = {}
        self._metadata: dict[str, dict[str, Any]] = {}

    def upsert(self, items: Sequence[tuple[str, list[float], dict[str, Any]]]) -> None:
        for record_id, vector, metadata in items:
            self._vectors[record_id] = list(vector)
            self._metadata[record_id] = dict(metadata)

    def search(
        self,
        query_vector: Sequence[float],
        *,
        top_k: int,
        candidates: Optional[Iterable[str]] = None,
    ) -> list[tuple[str, float]]:
        allowed = set(candidates) if candidates is not None else None
        scored: list[tuple[str, float]] = []
        for record_id, vector in self._vectors.items():
            if allowed is not None and record_id not in allowed:
                continue
            scored.append((record_id, cosine_similarity(query_vector, vector)))
        scored.sort(key=lambda kv: kv[1], reverse=True)
        return scored[:top_k]

    def metadata(self, record_id: str) -> dict[str, Any]:
        return self._metadata.get(record_id, {})

    def clear(self) -> None:
        self._vectors.clear()
        self._metadata.clear()

    def __len__(self) -> int:
        return len(self._vectors)


class PgVectorStore:
    """Postgres + pgvector store.

    Tenancy is expressed as a SQL predicate (`tenant = :tenant OR tenant IS NULL`)
    rather than a Python filter applied to results, so an isolation bug cannot be
    introduced by a caller forgetting to filter.
    """

    def __init__(self, engine: Any, *, dimension: int, table: str = "knowledge_vectors") -> None:
        self._engine = engine
        self._dimension = dimension
        self._table = table

    def ensure_schema(self) -> None:
        from sqlalchemy import text as sql  # type: ignore

        with self._engine.begin() as connection:
            connection.execute(sql("CREATE EXTENSION IF NOT EXISTS vector"))
            connection.execute(
                sql(
                    f"""
                    CREATE TABLE IF NOT EXISTS {self._table} (
                        record_id   TEXT PRIMARY KEY,
                        tenant      TEXT,
                        brand       TEXT,
                        collection  TEXT NOT NULL,
                        embedding   vector({self._dimension}) NOT NULL,
                        metadata    JSONB NOT NULL DEFAULT '{{}}'::jsonb
                    )
                    """
                )
            )
            # Partial-friendly composite index: nearly every query filters on tenant.
            connection.execute(
                sql(
                    f"CREATE INDEX IF NOT EXISTS {self._table}_tenant_idx "
                    f"ON {self._table} (tenant, brand)"
                )
            )
            connection.execute(
                sql(
                    f"CREATE INDEX IF NOT EXISTS {self._table}_embedding_idx "
                    f"ON {self._table} USING hnsw (embedding vector_cosine_ops)"
                )
            )

    def upsert(self, items: Sequence[tuple[str, list[float], dict[str, Any]]]) -> None:
        import json

        from sqlalchemy import text as sql  # type: ignore

        statement = sql(
            f"""
            INSERT INTO {self._table} (record_id, tenant, brand, collection, embedding, metadata)
            VALUES (:record_id, :tenant, :brand, :collection, :embedding, CAST(:metadata AS jsonb))
            ON CONFLICT (record_id) DO UPDATE SET
                tenant     = EXCLUDED.tenant,
                brand      = EXCLUDED.brand,
                collection = EXCLUDED.collection,
                embedding  = EXCLUDED.embedding,
                metadata   = EXCLUDED.metadata
            """
        )
        rows = [
            {
                "record_id": record_id,
                "tenant": metadata.get("tenant"),
                "brand": metadata.get("brand"),
                "collection": metadata.get("collection", ""),
                "embedding": _to_pgvector(vector),
                "metadata": json.dumps(metadata, default=str),
            }
            for record_id, vector, metadata in items
        ]
        with self._engine.begin() as connection:
            connection.execute(statement, rows)

    def search(
        self,
        query_vector: Sequence[float],
        *,
        top_k: int,
        candidates: Optional[Iterable[str]] = None,
        tenant: Optional[str] = None,
        brand: Optional[str] = None,
    ) -> list[tuple[str, float]]:
        from sqlalchemy import text as sql  # type: ignore

        clauses: list[str] = []
        params: dict[str, Any] = {
            "query": _to_pgvector(query_vector),
            "limit": top_k,
        }
        if tenant is not None:
            clauses.append("(tenant = :tenant OR tenant IS NULL)")
            params["tenant"] = tenant
        if brand is not None:
            clauses.append("(brand IS NULL OR lower(brand) = lower(:brand))")
            params["brand"] = brand
        if candidates is not None:
            ids = list(candidates)
            if not ids:
                return []
            clauses.append("record_id = ANY(:candidates)")
            params["candidates"] = ids

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        statement = sql(
            f"""
            SELECT record_id, 1 - (embedding <=> CAST(:query AS vector)) AS score
            FROM {self._table}
            {where}
            ORDER BY embedding <=> CAST(:query AS vector)
            LIMIT :limit
            """
        )
        try:
            with self._engine.connect() as connection:
                rows = connection.execute(statement, params).fetchall()
        except Exception as exc:  # noqa: BLE001
            raise RetrievalError(f"pgvector search failed: {exc}") from exc
        return [(row[0], max(0.0, min(1.0, float(row[1])))) for row in rows]

    def clear(self) -> None:
        from sqlalchemy import text as sql  # type: ignore

        with self._engine.begin() as connection:
            connection.execute(sql(f"TRUNCATE {self._table}"))

    def __len__(self) -> int:
        from sqlalchemy import text as sql  # type: ignore

        with self._engine.connect() as connection:
            return int(connection.execute(sql(f"SELECT count(*) FROM {self._table}")).scalar() or 0)


def _to_pgvector(vector: Sequence[float]) -> str:
    return "[" + ",".join(f"{v:.6f}" for v in vector) + "]"
