"""Verify generation collection schema and BM25 writes against real Qdrant."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from qdrant_client import AsyncQdrantClient, models

from app.config import get_settings
from app.constants import BM25_MODEL_NAME, SPARSE_VECTOR_NAME
from app.indexing.models import IndexPayload, IndexPoint
from app.repositories.qdrant import (
    QdrantIndexRepository,
    create_qdrant_client,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
]


@pytest_asyncio.fixture
async def qdrant() -> AsyncIterator[AsyncQdrantClient]:
    """Provide the configured real service while each test owns its collection."""
    settings = get_settings()
    client = create_qdrant_client(
        str(settings.qdrant_url),
        settings.qdrant_timeout_seconds,
    )

    try:
        yield client
    finally:
        await client.close()


def _point(
    generation_id: UUID,
    text: str,
    vector: tuple[float, ...],
) -> IndexPoint:
    """Create one minimal point with a complete production payload."""
    chunk_id = uuid4()

    return IndexPoint(
        id=chunk_id,
        dense_vector=vector,
        sparse_text=text,
        payload=IndexPayload(
            generation_id=generation_id,
            document_id="webhook-errors",
            document_version="1.0",
            section_id=uuid4(),
            section_anchor="delivery",
            heading_path=("Webhook errors", "Delivery"),
            chunk_id=chunk_id,
            parent_chunk_id=uuid4(),
            language="en",
            authority="canonical",
            effective_from=datetime(2026, 1, 1, tzinfo=UTC),
            effective_to=None,
            topics=("webhooks",),
            structure_type="paragraph",
            content_hash="a" * 64,
            start_offset=10,
            end_offset=50,
        ),
    )


async def test_create_upsert_verify_and_bm25_query(
    qdrant: AsyncQdrantClient,
) -> None:
    """Round-trip named vectors, strict payload verification, and exact identifier search."""
    generation_id = uuid4()
    collection_name = f"test_kb_{uuid4().hex}"
    repository = QdrantIndexRepository(
        qdrant,
        upsert_batch_size=1,
    )
    points = (
        _point(
            generation_id,
            "Webhook failed with exact identifier FD-4297.",
            (1.0, 0.0, 0.0),
        ),
        _point(
            generation_id,
            "Annual billing renewal policy.",
            (0.0, 1.0, 0.0),
        ),
    )

    try:
        await repository.create_generation_collection(
            collection_name,
            dimensions=3,
        )
        await repository.upsert_points(
            collection_name,
            points,
            dimensions=3,
        )

        verification = await repository.verify_generation_collection(
            collection_name,
            dimensions=3,
            generation_id=generation_id,
            expected_points=2,
        )

        response = await qdrant.query_points(
            collection_name=collection_name,
            query=models.Document(
                text="FD-4297",
                model=BM25_MODEL_NAME,
            ),
            using=SPARSE_VECTOR_NAME,
            limit=1,
            with_payload=True,
        )

        assert verification.points_count == 2
        assert str(response.points[0].id) == str(points[0].id)
        assert response.points[0].payload is not None
        assert response.points[0].payload["generation_id"] == str(generation_id)
    finally:
        if await qdrant.collection_exists(collection_name):
            await qdrant.delete_collection(collection_name)
