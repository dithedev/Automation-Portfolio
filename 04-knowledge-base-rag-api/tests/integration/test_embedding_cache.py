"""Verify durable embedding cache reuse and conflict detection in PostgreSQL."""

import hashlib

import pytest

from app.domain.errors import StorageConflict
from app.indexing.models import DenseEmbedding
from app.repositories.database import Database
from app.repositories.embedding_cache import PostgresEmbeddingCache

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _embedding(text: str, vector: tuple[float, ...]) -> DenseEmbedding:
    """Create a cache value keyed by the exact test text."""
    return DenseEmbedding(
        input_hash=hashlib.sha256(text.encode()).hexdigest(),
        vector=vector,
    )


async def test_cache_roundtrip_is_idempotent(database: Database) -> None:
    """Persist one vector and accept the same value on an identical later write."""
    cache = PostgresEmbeddingCache(database.sessions)
    value = _embedding("stable", (1.0, 0.0, 0.0))

    await cache.put_many(model="test-model", dimensions=3, embeddings=[value])
    await cache.put_many(model="test-model", dimensions=3, embeddings=[value])

    assert await cache.get_many(
        model="test-model",
        dimensions=3,
        input_hashes=[value.input_hash],
    ) == {value.input_hash: value.vector}


async def test_cache_isolated_by_model_and_dimensions(database: Database) -> None:
    """Treat incompatible embedding settings as ordinary independent cache misses."""
    cache = PostgresEmbeddingCache(database.sessions)
    value = _embedding("scoped", (1.0, 0.0, 0.0))
    await cache.put_many(model="first", dimensions=3, embeddings=[value])

    assert not await cache.get_many(
        model="second",
        dimensions=3,
        input_hashes=[value.input_hash],
    )
    assert not await cache.get_many(
        model="first",
        dimensions=2,
        input_hashes=[value.input_hash],
    )


async def test_cache_rejects_conflicting_existing_vector(database: Database) -> None:
    """Fail closed if one exact key is associated with incompatible vector bytes."""
    cache = PostgresEmbeddingCache(database.sessions)
    original = _embedding("collision", (1.0, 0.0, 0.0))
    conflicting = original.model_copy(update={"vector": (0.0, 1.0, 0.0)})
    await cache.put_many(model="test-model", dimensions=3, embeddings=[original])

    with pytest.raises(StorageConflict):
        await cache.put_many(
            model="test-model",
            dimensions=3,
            embeddings=[conflicting],
        )
