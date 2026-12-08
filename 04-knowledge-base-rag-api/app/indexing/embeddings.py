"""Batch dense inputs and validate every provider vector before storage."""

import hashlib
import math
from collections.abc import Sequence

from app.indexing.cache import EmbeddingCache
from app.indexing.errors import EmbeddingInputError, EmbeddingValidationError
from app.indexing.models import DenseEmbedding, ProviderEmbeddingBatch
from app.ingestion.tokenization import Tokenizer
from app.providers.embeddings import EmbeddingProvider
from app.texts.indexing import (
    EMBEDDING_BATCH_CONFIG_INVALID,
    EMBEDDING_DIMENSIONS_INVALID,
    EMBEDDING_INPUT_EMPTY,
    EMBEDDING_INPUT_TOO_LONG,
    EMBEDDING_NONFINITE,
    EMBEDDING_RESPONSE_COUNT_INVALID,
    EMBEDDING_RESPONSE_INDICES_INVALID,
    EMBEDDING_ZERO_VECTOR,
)


class DenseEmbeddingService:
    """Apply token-aware batching and fail closed on malformed vectors."""

    def __init__(
        self,
        provider: EmbeddingProvider,
        tokenizer: Tokenizer,
        *,
        model: str,
        dimensions: int,
        batch_size: int = 32,
        max_input_tokens: int = 8192,
        max_batch_tokens: int = 100000,
        cache: EmbeddingCache | None = None,
    ) -> None:
        """Retain validated provider and batching configuration."""
        if min(dimensions, batch_size, max_input_tokens, max_batch_tokens) <= 0:
            raise ValueError(EMBEDDING_BATCH_CONFIG_INVALID)
        if batch_size > 32 or max_batch_tokens < max_input_tokens:
            raise ValueError(EMBEDDING_BATCH_CONFIG_INVALID)

        self._provider = provider
        self._tokenizer = tokenizer
        self._model = model
        self._dimensions = dimensions
        self._batch_size = batch_size
        self._max_input_tokens = max_input_tokens
        self._max_batch_tokens = max_batch_tokens
        self._cache = cache

    async def embed(self, texts: Sequence[str]) -> tuple[DenseEmbedding, ...]:
        """Return validated vectors in the same order as exact input texts."""
        if not texts:
            return ()

        token_counts = [self._validate_input(text) for text in texts]
        input_hashes = tuple(self._input_hash(text) for text in texts)

        if self._cache is None:
            return await self._embed_uncached(texts, token_counts)

        cached = dict(
            await self._cache.get_many(
                model=self._model,
                dimensions=self._dimensions,
                input_hashes=input_hashes,
            )
        )
        missing_texts: list[str] = []
        missing_counts: list[int] = []
        seen_missing: set[str] = set()

        for text, token_count, input_hash in zip(
            texts,
            token_counts,
            input_hashes,
            strict=True,
        ):
            if input_hash not in cached and input_hash not in seen_missing:
                missing_texts.append(text)
                missing_counts.append(token_count)
                seen_missing.add(input_hash)

        generated = await self._embed_uncached(missing_texts, missing_counts)
        if generated:
            await self._cache.put_many(
                model=self._model,
                dimensions=self._dimensions,
                embeddings=generated,
            )
            cached.update({item.input_hash: item.vector for item in generated})

        result: list[DenseEmbedding] = []
        for input_hash in input_hashes:
            vector = cached[input_hash]
            self._validate_vector(vector)
            result.append(DenseEmbedding(input_hash=input_hash, vector=vector))
        return tuple(result)

    async def _embed_uncached(
        self,
        texts: Sequence[str],
        token_counts: Sequence[int],
    ) -> tuple[DenseEmbedding, ...]:
        """Call the provider only for supplied cache misses."""
        result: list[DenseEmbedding] = []

        for indices in self._batches(token_counts):
            batch_texts = [texts[index] for index in indices]
            response = await self._provider.embed(
                batch_texts,
                model=self._model,
                dimensions=self._dimensions,
            )
            result.extend(self._validate_response(batch_texts, response))

        return tuple(result)

    def _input_hash(self, text: str) -> str:
        """Hash exact UTF-8 input without lossy whitespace normalization."""
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def _validate_input(self, text: str) -> int:
        """Require nonblank text within the selected model's input budget."""
        if not text.strip():
            raise EmbeddingInputError(EMBEDDING_INPUT_EMPTY)

        token_count = self._tokenizer.count(text)
        if token_count > self._max_input_tokens:
            raise EmbeddingInputError(EMBEDDING_INPUT_TOO_LONG)
        return token_count

    def _batches(self, token_counts: Sequence[int]) -> tuple[tuple[int, ...], ...]:
        """Pack ordered inputs without exceeding item or aggregate token limits."""
        batches: list[tuple[int, ...]] = []
        current: list[int] = []
        current_tokens = 0

        for index, token_count in enumerate(token_counts):
            if current and (
                len(current) >= self._batch_size
                or current_tokens + token_count > self._max_batch_tokens
            ):
                batches.append(tuple(current))
                current = []
                current_tokens = 0

            current.append(index)
            current_tokens += token_count

        if current:
            batches.append(tuple(current))
        return tuple(batches)

    def _validate_response(
        self,
        texts: Sequence[str],
        response: ProviderEmbeddingBatch,
    ) -> list[DenseEmbedding]:
        """Verify response cardinality, ordering, dimensions, and numeric safety."""
        if len(response.items) != len(texts):
            raise EmbeddingValidationError(EMBEDDING_RESPONSE_COUNT_INVALID)

        by_index = {item.index: item for item in response.items}
        if len(by_index) != len(response.items) or set(by_index) != set(range(len(texts))):
            raise EmbeddingValidationError(EMBEDDING_RESPONSE_INDICES_INVALID)

        result: list[DenseEmbedding] = []
        for index, text in enumerate(texts):
            vector = by_index[index].vector
            self._validate_vector(vector)

            result.append(
                DenseEmbedding(
                    input_hash=self._input_hash(text),
                    vector=vector,
                )
            )
        return result

    def _validate_vector(self, vector: tuple[float, ...]) -> None:
        """Apply identical safety checks to provider and cached vectors."""
        if len(vector) != self._dimensions:
            raise EmbeddingValidationError(EMBEDDING_DIMENSIONS_INVALID)
        if not all(math.isfinite(value) for value in vector):
            raise EmbeddingValidationError(EMBEDDING_NONFINITE)
        if not any(value != 0.0 for value in vector):
            raise EmbeddingValidationError(EMBEDDING_ZERO_VECTOR)

    async def close(self) -> None:
        """Release the provider after the application stops using the service."""
        await self._provider.close()
