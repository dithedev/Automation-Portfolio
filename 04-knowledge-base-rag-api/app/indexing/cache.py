"""Declare cache operations independently of PostgreSQL implementation details."""

from collections.abc import Mapping, Sequence
from typing import Protocol

from app.indexing.models import DenseEmbedding
from app.texts.indexing import EMBEDDING_CACHE_CONFLICT


class EmbeddingCache(Protocol):
    """Read and retain vectors by exact input, model, and dimensions."""

    async def get_many(
        self,
        *,
        model: str,
        dimensions: int,
        input_hashes: Sequence[str],
    ) -> Mapping[str, tuple[float, ...]]:
        """Return only cache entries matching every requested parameter."""
        ...

    async def put_many(
        self,
        *,
        model: str,
        dimensions: int,
        embeddings: Sequence[DenseEmbedding],
    ) -> None:
        """Persist validated values without overwriting conflicting content."""
        ...


class MemoryEmbeddingCache:
    """Provide a deterministic process-local cache for unit tests and tools."""

    def __init__(self) -> None:
        """Create an empty cache keyed by model, dimensions, and input hash."""
        self._values: dict[tuple[str, int, str], tuple[float, ...]] = {}

    async def get_many(
        self,
        *,
        model: str,
        dimensions: int,
        input_hashes: Sequence[str],
    ) -> Mapping[str, tuple[float, ...]]:
        """Return a detached mapping for the requested exact keys."""
        return {
            input_hash: vector
            for input_hash in input_hashes
            if (vector := self._values.get((model, dimensions, input_hash))) is not None
        }

    async def put_many(
        self,
        *,
        model: str,
        dimensions: int,
        embeddings: Sequence[DenseEmbedding],
    ) -> None:
        """Store missing values while rejecting a hash-key collision."""
        for embedding in embeddings:
            key = (model, dimensions, embedding.input_hash)
            previous = self._values.get(key)
            if previous is not None and previous != embedding.vector:
                raise ValueError(EMBEDDING_CACHE_CONFLICT)
            self._values[key] = embedding.vector
