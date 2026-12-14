"""Verify generation-filtered dense, sparse, and hybrid search adapters."""

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from qdrant_client import models

from app.constants import DENSE_VECTOR_NAME, SPARSE_VECTOR_NAME
from app.repositories.qdrant import QdrantIndexRepository
from app.retrieval.models import ScoreType


class SearchFakeClient:
    """Capture query_points arguments for repository search unit tests."""

    def __init__(self) -> None:
        """Initialize captured calls and canned scored points."""
        self.calls: list[dict[str, Any]] = []
        self.points: list[Any] = []

    async def query_points(self, collection_name: str, **kwargs: Any) -> Any:
        """Return canned points and record the search request."""
        self.calls.append({"collection_name": collection_name, **kwargs})
        return SimpleNamespace(points=self.points)

    async def collection_exists(self, collection_name: str) -> bool:
        """Unused by search-only tests."""
        raise AssertionError(collection_name)


def _point(chunk_id: Any, score: float, generation_id: Any) -> Any:
    """Build one scored point payload matching production fields."""
    return SimpleNamespace(
        id=chunk_id,
        score=score,
        payload={
            "chunk_id": str(chunk_id),
            "generation_id": str(generation_id),
            "document_id": "plans-overview",
            "document_version": "1.0",
            "section_id": str(uuid4()),
            "section_anchor": "plan-table",
            "heading_path": ["Plans"],
            "parent_chunk_id": str(uuid4()),
            "previous_chunk_id": None,
            "next_chunk_id": None,
            "authority": "canonical",
            "content_hash": "a" * 64,
            "start_offset": 0,
            "end_offset": 10,
            "is_exception": False,
        },
    )


@pytest.mark.asyncio
async def test_search_dense_filters_generation_and_uses_exact() -> None:
    """Require exact dense search under the active generation filter."""
    client = SearchFakeClient()
    generation_id = uuid4()
    chunk_id = uuid4()
    client.points = [_point(chunk_id, 0.9, generation_id)]
    repository = QdrantIndexRepository(client)  # type: ignore[arg-type]

    hits = await repository.search_dense(
        "kb_active_collection",
        vector=(1.0, 0.0, 0.0),
        generation_id=generation_id,
        limit=5,
        exact=True,
    )

    assert len(hits) == 1
    assert hits[0].chunk_id == chunk_id
    assert hits[0].score_type is ScoreType.DENSE
    call = client.calls[0]
    assert call["using"] == DENSE_VECTOR_NAME
    assert call["search_params"].exact is True
    must = call["query_filter"].must
    assert must[0].key == "generation_id"
    assert must[1].key == "effective_from"
    assert isinstance(must[2], models.Filter)
    assert must[2].min_should is not None
    assert must[2].min_should.min_count == 1


@pytest.mark.asyncio
async def test_search_hybrid_uses_rrf_when_sparse_text_present() -> None:
    """Prefetch dense and BM25 branches then fuse with RRF."""
    client = SearchFakeClient()
    generation_id = uuid4()
    client.points = [_point(uuid4(), 0.5, generation_id)]
    repository = QdrantIndexRepository(client)  # type: ignore[arg-type]

    hits = await repository.search_hybrid(
        "kb_active_collection",
        vector=(0.0, 1.0, 0.0),
        sparse_text="annual payment",
        generation_id=generation_id,
        dense_prefetch=30,
        sparse_prefetch=30,
        fused_limit=20,
    )

    assert hits[0].score_type is ScoreType.RRF
    call = client.calls[0]
    assert isinstance(call["query"], models.RrfQuery)
    assert len(call["prefetch"]) == 2
    assert call["prefetch"][1].using == SPARSE_VECTOR_NAME


@pytest.mark.asyncio
async def test_search_hybrid_falls_back_to_dense_when_sparse_blank() -> None:
    """Skip the BM25 branch without failing the request."""
    client = SearchFakeClient()
    generation_id = uuid4()
    client.points = [_point(uuid4(), 0.4, generation_id)]
    repository = QdrantIndexRepository(client)  # type: ignore[arg-type]

    hits = await repository.search_hybrid(
        "kb_active_collection",
        vector=(0.0, 1.0, 0.0),
        sparse_text="   ",
        generation_id=generation_id,
        dense_prefetch=30,
        sparse_prefetch=30,
        fused_limit=20,
    )

    assert hits[0].score_type is ScoreType.DENSE
    assert "prefetch" not in client.calls[0] or client.calls[0].get("prefetch") is None


@pytest.mark.asyncio
async def test_search_sparse_skips_punctuation_only_without_calling_client() -> None:
    """Typed empty sparse (no alphanumeric terms) returns zero hits locally."""
    client = SearchFakeClient()
    repository = QdrantIndexRepository(client)  # type: ignore[arg-type]

    hits = await repository.search_sparse(
        "kb_active_collection",
        text="??? !!!",
        generation_id=uuid4(),
        limit=10,
    )

    assert hits == ()
    assert client.calls == []


@pytest.mark.asyncio
async def test_search_sparse_reraises_real_failures() -> None:
    """Non-empty sparse transport/validation failures must not be swallowed."""
    from app.indexing.errors import IndexValidationError

    class BoomClient(SearchFakeClient):
        """Search client that fails sparse queries with a transport error."""

        async def query_points(self, collection_name: str, **kwargs: Any) -> Any:
            """Raise a non-empty sparse search failure."""
            raise RuntimeError("qdrant sparse vector index unavailable")

    repository = QdrantIndexRepository(BoomClient())  # type: ignore[arg-type]
    with pytest.raises(IndexValidationError):
        await repository.search_sparse(
            "kb_active_collection",
            text="team monthly price",
            generation_id=uuid4(),
            limit=10,
        )
