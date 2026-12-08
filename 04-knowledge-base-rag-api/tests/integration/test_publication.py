"""Verify coordinated Qdrant alias and PostgreSQL generation publication."""

import hashlib
from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from qdrant_client import AsyncQdrantClient

from app.config import get_settings
from app.domain.enums import GenerationStatus
from app.domain.models import GenerationScope
from app.indexing.errors import IndexGenerationMismatch
from app.indexing.publication import PublicationCoordinator
from app.repositories.database import Database
from app.repositories.qdrant import (
    QdrantIndexRepository,
    create_qdrant_client,
)
from app.repositories.unit_of_work import UnitOfWork

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
]


@pytest_asyncio.fixture
async def qdrant() -> AsyncIterator[AsyncQdrantClient]:
    """Provide the configured service while every test owns its collections and alias."""
    settings = get_settings()
    client = create_qdrant_client(
        str(settings.qdrant_url),
        settings.qdrant_timeout_seconds,
    )

    try:
        yield client
    finally:
        await client.close()


def _hash(value: str) -> str:
    """Create a valid unique generation fingerprint."""
    return hashlib.sha256(
        value.encode(),
    ).hexdigest()


async def _candidate(
    database: Database,
    collection_name: str,
) -> GenerationScope:
    """Create and validate one publication candidate in PostgreSQL."""
    async with UnitOfWork(database.sessions) as work:
        corpus = await work.corpora.create(
            f"publication-{uuid4()}",
        )
        generation = await work.generations.create(
            corpus.id,
            _hash(collection_name),
            collection_name,
        )
        scope = GenerationScope(
            corpus_id=corpus.id,
            generation_id=generation.id,
        )
        await work.generations.mark_validated(scope)
        await work.commit()

    return scope


async def _next_candidate(
    database: Database,
    corpus_id: UUID,
    collection_name: str,
) -> GenerationScope:
    """Create and validate a replacement candidate for an existing corpus."""
    async with UnitOfWork(database.sessions) as work:
        generation = await work.generations.create(
            corpus_id,
            _hash(collection_name),
            collection_name,
        )
        scope = GenerationScope(
            corpus_id=corpus_id,
            generation_id=generation.id,
        )
        await work.generations.mark_validated(scope)
        await work.commit()

    return scope


async def test_publish_switches_alias_and_database_pointer(
    database: Database,
    qdrant: AsyncQdrantClient,
) -> None:
    """Activate two generations while retaining and retiring the first one."""
    alias_name = f"test_active_{uuid4().hex}"
    first_collection = f"test_kb_{uuid4().hex}"
    second_collection = f"test_kb_{uuid4().hex}"

    index = QdrantIndexRepository(qdrant)
    coordinator = PublicationCoordinator(
        lambda: UnitOfWork(database.sessions),
        index,
        active_alias=alias_name,
    )

    first = await _candidate(
        database,
        first_collection,
    )
    second = await _next_candidate(
        database,
        first.corpus_id,
        second_collection,
    )

    try:
        await index.create_generation_collection(
            first_collection,
            dimensions=3,
        )
        await index.create_generation_collection(
            second_collection,
            dimensions=3,
        )

        first_published = await coordinator.publish(first)
        second_published = await coordinator.publish(second)

        assert first_published.status is GenerationStatus.PUBLISHED
        assert second_published.status is GenerationStatus.PUBLISHED
        assert await index.get_alias_target(alias_name) == second_collection

        async with UnitOfWork(database.sessions) as work:
            corpus = await work.corpora.get(first.corpus_id)
            retired = await work.generations.get(first)

        assert corpus.active_generation_id == second.generation_id
        assert retired.status is GenerationStatus.RETIRED
    finally:
        await index.remove_alias(alias_name)

        for collection_name in (
            first_collection,
            second_collection,
        ):
            if await qdrant.collection_exists(collection_name):
                await qdrant.delete_collection(collection_name)


async def test_consistency_check_fails_closed_on_alias_mismatch(
    database: Database,
    qdrant: AsyncQdrantClient,
) -> None:
    """Reject a request when the public alias no longer matches PostgreSQL."""
    alias_name = f"test_active_{uuid4().hex}"
    collection_name = f"test_kb_{uuid4().hex}"
    wrong_collection = f"test_kb_{uuid4().hex}"

    index = QdrantIndexRepository(qdrant)
    coordinator = PublicationCoordinator(
        lambda: UnitOfWork(database.sessions),
        index,
        active_alias=alias_name,
    )

    scope = await _candidate(
        database,
        collection_name,
    )

    try:
        await index.create_generation_collection(
            collection_name,
            dimensions=3,
        )
        await index.create_generation_collection(
            wrong_collection,
            dimensions=3,
        )

        await coordinator.publish(scope)
        await index.switch_alias(
            alias_name,
            wrong_collection,
        )

        with pytest.raises(IndexGenerationMismatch):
            await coordinator.check_consistency(scope)
    finally:
        await index.remove_alias(alias_name)

        for name in (
            collection_name,
            wrong_collection,
        ):
            if await qdrant.collection_exists(name):
                await qdrant.delete_collection(name)
