"""BM25 lexical retrieval.

Implemented directly rather than pulled from a library because automotive evidence
retrieval hinges on rare exact tokens — "225", "lb-ft", "xdrive", "5.7l" — and BM25's
IDF term rewards precisely those. A dense embedding alone will happily rank "230
horsepower" beside "225 horsepower"; the lexical channel is what keeps the exact
figure on top.

Pure Python, no dependencies, deterministic.
"""

from __future__ import annotations

import math
from collections import Counter
from typing import Iterable, Optional, Sequence

from app.domain.text import tokenize

#: Standard Okapi BM25 parameters.
K1 = 1.5
B = 0.75


class BM25Index:
    """In-memory BM25 index over a fixed set of documents."""

    def __init__(self, documents: Sequence[tuple[str, str]]) -> None:
        """`documents` is a sequence of `(doc_id, text)`."""
        self._doc_ids: list[str] = []
        self._tokens: list[Counter] = []
        self._lengths: list[int] = []
        self._df: Counter = Counter()

        for doc_id, text in documents:
            tokens = Counter(tokenize(text))
            self._doc_ids.append(doc_id)
            self._tokens.append(tokens)
            self._lengths.append(sum(tokens.values()))
            self._df.update(tokens.keys())

        self._n = len(self._doc_ids)
        self._avg_len = (sum(self._lengths) / self._n) if self._n else 0.0
        self._position = {doc_id: i for i, doc_id in enumerate(self._doc_ids)}

    def __len__(self) -> int:
        return self._n

    def _idf(self, term: str) -> float:
        df = self._df.get(term, 0)
        if df == 0:
            return 0.0
        # Robertson/Sparck-Jones IDF with the +1 guard that keeps it non-negative.
        return math.log(1.0 + (self._n - df + 0.5) / (df + 0.5))

    def score(self, query: str, *, candidates: Optional[Iterable[str]] = None) -> dict[str, float]:
        """Raw BM25 scores for the query, optionally restricted to `candidates`.

        Restricting to candidates is how tenant scoping reaches the ranker: the
        caller passes only the record ids the active scope permits, so a foreign
        dealer's record can never surface even at rank 1.
        """
        terms = tokenize(query)
        if not terms or self._n == 0:
            return {}

        indices = (
            range(self._n)
            if candidates is None
            else [self._position[c] for c in candidates if c in self._position]
        )

        weights = {term: self._idf(term) for term in set(terms)}
        scores: dict[str, float] = {}

        for i in indices:
            tokens = self._tokens[i]
            length = self._lengths[i] or 1
            total = 0.0
            for term in set(terms):
                tf = tokens.get(term, 0)
                if tf == 0:
                    continue
                idf = weights[term]
                if idf <= 0:
                    continue
                denominator = tf + K1 * (1 - B + B * length / (self._avg_len or 1))
                total += idf * (tf * (K1 + 1)) / denominator
            if total > 0:
                scores[self._doc_ids[i]] = total
        return scores

    def search(
        self,
        query: str,
        *,
        top_k: int = 10,
        candidates: Optional[Iterable[str]] = None,
    ) -> list[tuple[str, float]]:
        """Top-k `(doc_id, normalized_score)` where the best hit scores 1.0.

        Scores are normalized per query because BM25 is unbounded; downstream fusion
        and the confidence formula both need a comparable 0-1 signal.
        """
        scores = self.score(query, candidates=candidates)
        if not scores:
            return []
        best = max(scores.values()) or 1.0
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:top_k]
        return [(doc_id, round(score / best, 6)) for doc_id, score in ranked]
