"""Map Qdrant transport failures to IndexUnavailable."""

from __future__ import annotations

import pytest

from app.indexing.errors import IndexUnavailable
from app.repositories.qdrant import QdrantIndexRepository
from app.texts.indexing import INDEX_TRANSPORT_UNAVAILABLE


class _DownClient:
    """Fake Qdrant client whose alias listing fails like a refused connection."""

    async def get_aliases(self) -> object:
        """Raise a connection-style failure."""
        raise ConnectionError("connection refused")


@pytest.mark.asyncio
async def test_get_alias_target_maps_connection_refused() -> None:
    """Alias resolution must not leak bare transport errors to HTTP 500."""
    repository = QdrantIndexRepository(_DownClient())  # type: ignore[arg-type]
    with pytest.raises(IndexUnavailable) as excinfo:
        await repository.get_alias_target("kb_active")
    assert str(excinfo.value) == INDEX_TRANSPORT_UNAVAILABLE
