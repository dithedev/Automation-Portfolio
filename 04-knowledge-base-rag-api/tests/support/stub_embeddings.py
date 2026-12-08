"""Test-only embedding stub (not a product Fake mode)."""

import hashlib
import math
from collections.abc import Sequence

from app.indexing.errors import EmbeddingProviderError
from app.indexing.models import ProviderEmbedding, ProviderEmbeddingBatch
from app.texts.indexing import EMBEDDING_PROVIDER_FAILED


class StubEmbeddingProvider:
    """Generate stable normalized vectors without credentials or network calls."""

    def __init__(self, *, fail_on_call: int | None = None) -> None:
        """Optionally fail one numbered call for publication rollback tests."""
        self.calls = 0
        self.inputs: list[tuple[str, ...]] = []
        self._fail_on_call = fail_on_call

    async def embed(
        self,
        texts: Sequence[str],
        *,
        model: str,
        dimensions: int,
    ) -> ProviderEmbeddingBatch:
        """Return reproducible vectors derived from exact text and model settings."""
        self.calls += 1
        self.inputs.append(tuple(texts))

        if self.calls == self._fail_on_call:
            raise EmbeddingProviderError(EMBEDDING_PROVIDER_FAILED)

        return ProviderEmbeddingBatch(
            items=tuple(
                ProviderEmbedding(
                    index=index,
                    vector=self._vector(text, model, dimensions),
                )
                for index, text in enumerate(texts)
            ),
            prompt_tokens=sum(max(1, len(text.split())) for text in texts),
        )

    def _vector(self, text: str, model: str, dimensions: int) -> tuple[float, ...]:
        """Expand SHA-256 blocks and normalize the resulting signed values."""
        seed = f"{model}\0{dimensions}\0{text}".encode()
        values: list[float] = []
        counter = 0

        while len(values) < dimensions:
            block = hashlib.sha256(seed + counter.to_bytes(4, "big")).digest()
            values.extend((byte - 127.5) / 127.5 for byte in block)
            counter += 1

        vector = values[:dimensions]
        norm = math.sqrt(sum(value * value for value in vector))
        return tuple(value / norm for value in vector)

    async def close(self) -> None:
        """Satisfy the provider lifecycle without owning external resources."""
