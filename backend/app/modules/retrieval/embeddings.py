"""Embedding providers.

`HashingEmbedder` is the default: a deterministic, dependency-free feature-hashing
embedder over token unigrams and bigrams. It is not a semantic model and does not
pretend to be — its job is to give the vector channel a working, reproducible
implementation so the hybrid retriever, the pgvector schema, and the tests all
function without a network call or a model download.

Swap in a real embedding service for production by implementing `EmbeddingProvider`
and registering it in the container; nothing else changes.
"""

from __future__ import annotations

import hashlib
import math
from typing import Protocol, Sequence

from app.domain.text import ngrams, tokenize


class EmbeddingProvider(Protocol):
    """Turns text into a fixed-length vector."""

    name: str
    dimension: int

    def embed(self, text: str) -> list[float]: ...

    def embed_batch(self, texts: Sequence[str]) -> list[list[float]]: ...


class HashingEmbedder:
    """Deterministic feature-hashing embedder.

    Unigrams and bigrams are hashed into `dimension` buckets with a signed hash (the
    sign cancels collisions in expectation rather than compounding them), weighted by
    sub-linear term frequency, then L2-normalized so cosine similarity is a dot
    product.
    """

    name = "hashing-local"

    def __init__(self, dimension: int = 768) -> None:
        if dimension < 16:
            raise ValueError("Embedding dimension must be at least 16.")
        self.dimension = dimension

    def embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dimension
        tokens = tokenize(text)
        if not tokens:
            return vector

        features: dict[str, float] = {}
        for token in tokens:
            features[token] = features.get(token, 0.0) + 1.0
        for bigram in ngrams(tokens, 2):
            # Bigrams carry the phrase signal ("towing capacity", "due at signing")
            # that single tokens lose; weight them slightly below unigrams.
            features[bigram] = features.get(bigram, 0.0) + 0.6

        for feature, count in features.items():
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
            bucket = int.from_bytes(digest[:4], "big") % self.dimension
            sign = 1.0 if digest[4] & 1 else -1.0
            vector[bucket] += sign * (1.0 + math.log(count))

        norm = math.sqrt(sum(v * v for v in vector))
        if norm > 0:
            vector = [v / norm for v in vector]
        return vector

    def embed_batch(self, texts: Sequence[str]) -> list[list[float]]:
        return [self.embed(t) for t in texts]


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity, clamped to [0, 1] for use as a retrieval score."""
    if len(a) != len(b):
        raise ValueError(f"Vector length mismatch: {len(a)} vs {len(b)}.")
    dot = sum(x * y for x, y in zip(a, b))
    return max(0.0, min(1.0, dot))


def build_embedder(backend: str, dimension: int) -> EmbeddingProvider:
    """Factory used by the dependency container."""
    if backend in ("local", "hashing", ""):
        return HashingEmbedder(dimension)
    raise ValueError(
        f"Unknown embedding backend '{backend}'. Supported: 'local'. "
        "Add a provider in app/modules/retrieval/embeddings.py to extend this."
    )
