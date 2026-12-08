"""Declare the provider boundary used by dense embedding orchestration."""

from collections.abc import Sequence
from typing import Protocol

from app.indexing.models import ProviderEmbeddingBatch


class EmbeddingProvider(Protocol):
    """Generate one indexed vector for every supplied text."""

    async def embed(
        self,
        texts: Sequence[str],
        *,
        model: str,
        dimensions: int,
    ) -> ProviderEmbeddingBatch:
        """Return vectors without silently reordering the provider response."""
        ...

    async def close(self) -> None:
        """Release provider-owned network resources."""
        ...
