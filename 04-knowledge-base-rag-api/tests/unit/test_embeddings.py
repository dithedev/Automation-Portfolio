"""Verify embedding batching, deterministic fakes, and strict validation."""

import math
from collections.abc import Sequence

import pytest

from app.indexing.cache import MemoryEmbeddingCache
from app.indexing.embeddings import DenseEmbeddingService
from app.indexing.errors import EmbeddingInputError, EmbeddingValidationError
from app.indexing.models import DenseEmbedding, ProviderEmbedding, ProviderEmbeddingBatch
from app.texts.indexing import (
    EMBEDDING_DIMENSIONS_INVALID,
    EMBEDDING_INPUT_EMPTY,
    EMBEDDING_INPUT_TOO_LONG,
    EMBEDDING_NONFINITE,
    EMBEDDING_RESPONSE_COUNT_INVALID,
    EMBEDDING_RESPONSE_INDICES_INVALID,
    EMBEDDING_ZERO_VECTOR,
)
from tests.support.stub_embeddings import StubEmbeddingProvider


class WordTokenizer:
    """Count whitespace-separated words for predictable batching tests."""

    def count(self, text: str) -> int:
        """Return a stable compact test token count."""
        return len(text.split())


class StaticProvider:
    """Return one configured provider response without network access."""

    def __init__(self, response: ProviderEmbeddingBatch) -> None:
        """Retain the response used by one validation test."""
        self.response = response

    async def embed(
        self,
        texts: Sequence[str],
        *,
        model: str,
        dimensions: int,
    ) -> ProviderEmbeddingBatch:
        """Ignore request metadata and return the configured malformed response."""
        del texts, model, dimensions
        return self.response

    async def close(self) -> None:
        """Satisfy the provider protocol without external resources."""


def _service(
    provider: StubEmbeddingProvider | StaticProvider,
    *,
    cache: MemoryEmbeddingCache | None = None,
) -> DenseEmbeddingService:
    """Build a small deterministic service used by validation tests."""
    return DenseEmbeddingService(
        provider,
        WordTokenizer(),
        model="test-embedding-model",
        dimensions=4,
        batch_size=2,
        max_input_tokens=4,
        max_batch_tokens=5,
        cache=cache,
    )


@pytest.mark.asyncio
async def test_batches_by_item_and_token_limits_without_reordering() -> None:
    """Split requests predictably and preserve input-to-vector mapping."""
    provider = StubEmbeddingProvider()
    service = _service(provider)
    texts = ("one two three", "four five", "six", "seven")

    first = await service.embed(texts)
    second = await service.embed(texts)

    assert provider.inputs == [
        ("one two three", "four five"),
        ("six", "seven"),
        ("one two three", "four five"),
        ("six", "seven"),
    ]
    assert first == second
    assert len(first) == len(texts)
    assert all(len(item.vector) == 4 for item in first)
    assert all(math.isclose(sum(value * value for value in item.vector), 1.0) for item in first)


@pytest.mark.asyncio
async def test_rejects_blank_and_oversized_inputs_before_provider_call() -> None:
    """Avoid paid calls for invalid input and reject every unsafe request."""
    provider = StubEmbeddingProvider()
    service = _service(provider)

    with pytest.raises(EmbeddingInputError, match=EMBEDDING_INPUT_EMPTY):
        await service.embed(["   "])
    with pytest.raises(EmbeddingInputError, match=EMBEDDING_INPUT_TOO_LONG):
        await service.embed(["one two three four five"])

    assert provider.calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("items", "message"),
    [
        ((), EMBEDDING_RESPONSE_COUNT_INVALID),
        (
            (ProviderEmbedding(index=1, vector=(1.0, 0.0, 0.0, 0.0)),),
            EMBEDDING_RESPONSE_INDICES_INVALID,
        ),
        (
            (ProviderEmbedding(index=0, vector=(1.0, 0.0)),),
            EMBEDDING_DIMENSIONS_INVALID,
        ),
        (
            (ProviderEmbedding(index=0, vector=(math.nan, 0.0, 0.0, 0.0)),),
            EMBEDDING_NONFINITE,
        ),
        (
            (ProviderEmbedding(index=0, vector=(0.0, 0.0, 0.0, 0.0)),),
            EMBEDDING_ZERO_VECTOR,
        ),
    ],
)
async def test_rejects_malformed_provider_responses(
    items: tuple[ProviderEmbedding, ...],
    message: str,
) -> None:
    """Fail closed before an invalid vector can reach Qdrant or a cache."""
    service = _service(StaticProvider(ProviderEmbeddingBatch(items=items, prompt_tokens=0)))

    with pytest.raises(EmbeddingValidationError, match=message):
        await service.embed(["valid"])


@pytest.mark.asyncio
async def test_empty_sequence_is_a_noop() -> None:
    """Return immediately without calling the paid provider for no inputs."""
    provider = StubEmbeddingProvider()

    assert await _service(provider).embed([]) == ()
    assert provider.calls == 0


@pytest.mark.asyncio
async def test_cache_skips_provider_and_preserves_duplicate_order() -> None:
    """Generate each exact miss once and serve later requests entirely from cache."""
    provider = StubEmbeddingProvider()
    cache = MemoryEmbeddingCache()
    service = _service(provider, cache=cache)
    texts = ("same text", "other", "same text")

    first = await service.embed(texts)
    second = await service.embed(texts)

    assert provider.calls == 1
    assert provider.inputs == [("same text", "other")]
    assert first == second
    assert first[0] == first[2]


@pytest.mark.asyncio
async def test_cache_key_includes_model_and_dimensions() -> None:
    """Avoid reusing vectors produced with incompatible generation settings."""
    cache = MemoryEmbeddingCache()
    first_provider = StubEmbeddingProvider()
    second_provider = StubEmbeddingProvider()
    first = _service(first_provider, cache=cache)
    second = DenseEmbeddingService(
        second_provider,
        WordTokenizer(),
        model="different-model",
        dimensions=4,
        batch_size=2,
        max_input_tokens=4,
        max_batch_tokens=5,
        cache=cache,
    )

    await first.embed(["same text"])
    await second.embed(["same text"])

    assert first_provider.calls == 1
    assert second_provider.calls == 1


@pytest.mark.asyncio
async def test_memory_cache_rejects_conflicting_vector_for_same_key() -> None:
    """Refuse to overwrite a cached hash with a different dense vector."""
    cache = MemoryEmbeddingCache()
    embedding = DenseEmbedding(input_hash="a" * 64, vector=(1.0, 0.0, 0.0, 0.0))
    await cache.put_many(model="m", dimensions=4, embeddings=[embedding])

    with pytest.raises(ValueError, match="conflicting vector"):
        await cache.put_many(
            model="m",
            dimensions=4,
            embeddings=[
                DenseEmbedding(input_hash="a" * 64, vector=(0.0, 1.0, 0.0, 0.0)),
            ],
        )


@pytest.mark.asyncio
async def test_cache_miss_when_only_dimensions_change() -> None:
    """Treat identical text under different dimensions as a separate cache key."""
    cache = MemoryEmbeddingCache()
    first_provider = StubEmbeddingProvider()
    second_provider = StubEmbeddingProvider()
    first = _service(first_provider, cache=cache)
    second = DenseEmbeddingService(
        second_provider,
        WordTokenizer(),
        model="text-embedding-3-small",
        dimensions=3,
        batch_size=2,
        max_input_tokens=4,
        max_batch_tokens=5,
        cache=cache,
    )

    await first.embed(["same text"])
    await second.embed(["same text"])

    assert first_provider.calls == 1
    assert second_provider.calls == 1
