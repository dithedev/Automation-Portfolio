"""Test ingestion gates against real PostgreSQL and Qdrant with fake embeddings."""

from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from qdrant_client import AsyncQdrantClient

from app.config import get_settings
from app.domain.enums import GenerationStatus
from app.domain.models import GenerationScope
from app.indexing.embeddings import DenseEmbeddingService
from app.indexing.errors import EmbeddingProviderError
from app.indexing.publication import PublicationCoordinator
from app.indexing.reconciliation import IndexReconciliation, ReconcileAction
from app.ingestion.tokenization import TiktokenTokenizer
from app.repositories.database import Database
from app.repositories.qdrant import QdrantIndexRepository, create_qdrant_client
from app.repositories.unit_of_work import UnitOfWork
from app.services.ingestion import IngestionOutcome, IngestionService
from tests.support.stub_embeddings import StubEmbeddingProvider

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_MINIMAL_DOC = """---
document_id: ingest-fixture
title: Ingest fixture
language: en
version: '1.0'
status: active
effective_from: 2026-01-01T00:00:00Z
effective_to: null
updated_at: 2026-01-01T00:00:00Z
authority: canonical
topics: [billing, limits]
supersedes: null
---
# Ingest fixture

Team monthly price is USD 24.

## Limits

| Plan | Executions |
|---|---:|
| Team | 5,000 |

An exception: refunds never reopen a closed billing period.
"""


@pytest_asyncio.fixture
async def qdrant() -> AsyncIterator[AsyncQdrantClient]:
    """Provide the configured Qdrant service for one test."""
    settings = get_settings()
    client = create_qdrant_client(
        str(settings.qdrant_url),
        settings.qdrant_timeout_seconds,
    )
    try:
        yield client
    finally:
        await client.close()


def _write_corpus(root: Path) -> Path:
    """Create one valid Markdown source under a temporary corpus root."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "ingest-fixture.md").write_text(_MINIMAL_DOC, encoding="utf-8")
    return root


def _service(
    database: Database,
    qdrant: AsyncQdrantClient,
    provider: StubEmbeddingProvider,
    *,
    alias: str,
    dimensions: int = 8,
) -> IngestionService:
    """Wire ingest with an injectable fake embedding provider."""
    settings = get_settings()
    index = QdrantIndexRepository(qdrant, upsert_batch_size=16)
    embeddings = DenseEmbeddingService(
        provider,
        TiktokenTokenizer(),
        model=settings.embedding_model,
        dimensions=dimensions,
        batch_size=8,
        max_input_tokens=8192,
        max_batch_tokens=100000,
    )
    return IngestionService(
        lambda: UnitOfWork(database.sessions),
        index,
        embeddings,
        active_alias=alias,
        collection_prefix=f"test_{uuid4().hex[:8]}",
        embedding_model=settings.embedding_model,
        embedding_dimensions=dimensions,
        answer_model=settings.openai_model,
    )


async def test_ingest_publishes_and_identical_reingest_skips_provider(
    database: Database,
    qdrant: AsyncQdrantClient,
    tmp_path: Path,
) -> None:
    """Build once, then prove an identical corpus never calls the embedding provider."""
    source = _write_corpus(tmp_path / "corpus")
    alias = f"test_alias_{uuid4().hex}"
    provider = StubEmbeddingProvider()
    service = _service(database, qdrant, provider, alias=alias)
    corpus_name = f"ingest-{uuid4()}"

    first = await service.ingest(source, corpus_name=corpus_name)
    assert first.outcome is IngestionOutcome.BUILT
    assert first.generation_id is not None
    assert first.provider_calls >= 1
    assert first.child_points >= 1
    first_calls = provider.calls

    async with UnitOfWork(database.sessions) as work:
        corpus = await work.corpora.get_by_name(corpus_name)
        assert corpus is not None
        active = await work.generations.get_active(corpus.id)
        assert active is not None
        assert active.status is GenerationStatus.PUBLISHED

    assert await qdrant.collection_exists(first.collection_name or "")
    aliases = await qdrant.get_aliases()
    assert any(
        item.alias_name == alias and item.collection_name == first.collection_name
        for item in aliases.aliases
    )

    second = await service.ingest(source, corpus_name=corpus_name)
    assert second.outcome is IngestionOutcome.NO_OP
    assert second.generation_id == first.generation_id
    assert second.provider_calls == 0
    assert provider.calls == first_calls

    if first.collection_name:
        await qdrant.delete_collection(first.collection_name)
    await QdrantIndexRepository(qdrant).remove_alias(alias)


async def test_failed_embedding_keeps_previous_active_generation(
    database: Database,
    qdrant: AsyncQdrantClient,
    tmp_path: Path,
) -> None:
    """Leave the published alias untouched when a later embed call fails."""
    source = _write_corpus(tmp_path / "corpus")
    alias = f"test_alias_{uuid4().hex}"
    provider = StubEmbeddingProvider()
    service = _service(database, qdrant, provider, alias=alias)
    corpus_name = f"fail-{uuid4()}"

    first = await service.ingest(source, corpus_name=corpus_name)
    assert first.outcome is IngestionOutcome.BUILT
    old_collection = first.collection_name
    assert old_collection is not None

    (source / "ingest-fixture.md").write_text(
        _MINIMAL_DOC.replace("USD 24", "USD 25"),
        encoding="utf-8",
    )
    failing = StubEmbeddingProvider(fail_on_call=1)
    failing_service = _service(database, qdrant, failing, alias=alias)

    with pytest.raises(EmbeddingProviderError):
        await failing_service.ingest(source, corpus_name=corpus_name)

    async with UnitOfWork(database.sessions) as work:
        corpus = await work.corpora.get_by_name(corpus_name)
        assert corpus is not None
        active = await work.generations.get_active(corpus.id)
        assert active is not None
        assert active.id == first.generation_id
        assert active.collection_name == old_collection
        generations = await work.generations.list_for_corpus(corpus.id)
        assert any(item.status is GenerationStatus.FAILED for item in generations)

    target = await QdrantIndexRepository(qdrant).get_alias_target(alias)
    assert target == old_collection

    await qdrant.delete_collection(old_collection)
    await QdrantIndexRepository(qdrant).remove_alias(alias)


async def test_interrupted_activation_reconcile_completes_publication(
    database: Database,
    qdrant: AsyncQdrantClient,
    tmp_path: Path,
) -> None:
    """Complete a validated candidate when the alias advanced before the DB pointer."""
    source = _write_corpus(tmp_path / "corpus")
    alias = f"test_alias_{uuid4().hex}"
    provider = StubEmbeddingProvider()
    service = _service(database, qdrant, provider, alias=alias)
    corpus_name = f"reconcile-{uuid4()}"

    first = await service.ingest(source, corpus_name=corpus_name)
    assert first.collection_name is not None

    index = QdrantIndexRepository(qdrant)
    candidate_collection = f"test_kb_{uuid4().hex}"
    await index.create_generation_collection(candidate_collection, dimensions=8)

    async with UnitOfWork(database.sessions) as work:
        corpus = await work.corpora.get_by_name(corpus_name)
        assert corpus is not None
        candidate = await work.generations.create(
            corpus.id,
            "b" * 64,
            candidate_collection,
        )
        await work.generations.mark_validated(
            GenerationScope(corpus_id=corpus.id, generation_id=candidate.id)
        )
        await work.commit()
        corpus_id = corpus.id
        candidate_id = candidate.id

    await index.switch_alias(alias, candidate_collection)

    reconciliation = IndexReconciliation(
        lambda: UnitOfWork(database.sessions),
        index,
        active_alias=alias,
        retention_previous=2,
    )
    result = await reconciliation.reconcile(corpus_id)
    assert result.action is ReconcileAction.COMPLETED_PUBLICATION
    assert result.active_generation_id == candidate_id
    assert result.alias_target == candidate_collection

    async with UnitOfWork(database.sessions) as work:
        active = await work.generations.get_active(corpus_id)
        assert active is not None
        assert active.id == candidate_id

    for collection in {first.collection_name, candidate_collection}:
        if await qdrant.collection_exists(collection):
            await qdrant.delete_collection(collection)
    await index.remove_alias(alias)


async def test_prune_retains_active_plus_two_previous(
    database: Database,
    qdrant: AsyncQdrantClient,
    tmp_path: Path,
) -> None:
    """Delete older generations while never removing the active collection."""
    source = _write_corpus(tmp_path / "corpus")
    alias = f"test_alias_{uuid4().hex}"
    provider = StubEmbeddingProvider()
    service = _service(database, qdrant, provider, alias=alias)
    corpus_name = f"prune-{uuid4()}"
    collections: list[str] = []

    for index, price in enumerate(("21", "22", "23", "24")):
        (source / "ingest-fixture.md").write_text(
            _MINIMAL_DOC.replace("USD 24", f"USD {price}"),
            encoding="utf-8",
        )
        result = await service.ingest(source, corpus_name=corpus_name)
        assert result.outcome is IngestionOutcome.BUILT
        assert result.collection_name is not None
        collections.append(result.collection_name)
        del index

    async with UnitOfWork(database.sessions) as work:
        corpus = await work.corpora.get_by_name(corpus_name)
        assert corpus is not None
        corpus_id = corpus.id
        active_before = await work.generations.get_active(corpus_id)
        assert active_before is not None

    reconciliation = IndexReconciliation(
        lambda: UnitOfWork(database.sessions),
        QdrantIndexRepository(qdrant),
        active_alias=alias,
        retention_previous=2,
    )
    pruned = await reconciliation.prune(corpus_id)
    assert active_before.id in pruned.retained_generation_ids
    assert len(pruned.retained_generation_ids) == 3
    assert len(pruned.pruned_collections) >= 1

    async with UnitOfWork(database.sessions) as work:
        active = await work.generations.get_active(corpus_id)
        assert active is not None
        assert active.id == active_before.id

    assert await qdrant.collection_exists(active_before.collection_name)
    for collection_name in pruned.pruned_collections:
        assert not await qdrant.collection_exists(collection_name)

    for collection in collections:
        if await qdrant.collection_exists(collection):
            await qdrant.delete_collection(collection)
    await QdrantIndexRepository(qdrant).remove_alias(alias)


async def test_alias_pointer_mismatch_fails_closed(
    database: Database,
    qdrant: AsyncQdrantClient,
) -> None:
    """Surface INDEX_GENERATION_MISMATCH when alias and pointer disagree."""
    from app.indexing.errors import IndexGenerationMismatch

    alias = f"test_alias_{uuid4().hex}"
    index = QdrantIndexRepository(qdrant)
    collection = f"test_kb_{uuid4().hex}"
    await index.create_generation_collection(collection, dimensions=8)

    async with UnitOfWork(database.sessions) as work:
        corpus = await work.corpora.create(f"mismatch-{uuid4()}")
        generation = await work.generations.create(
            corpus.id,
            "a" * 64,
            collection,
        )
        scope = GenerationScope(corpus_id=corpus.id, generation_id=generation.id)
        await work.generations.mark_validated(scope)
        await work.generations.publish(scope)
        await work.commit()

    await index.switch_alias(alias, collection)
    other = f"test_kb_{uuid4().hex}"
    await index.create_generation_collection(other, dimensions=8)
    await index.switch_alias(alias, other)

    publisher = PublicationCoordinator(
        lambda: UnitOfWork(database.sessions),
        index,
        active_alias=alias,
    )
    with pytest.raises(IndexGenerationMismatch):
        await publisher.check_consistency(scope)

    await index.remove_alias(alias)
    await qdrant.delete_collection(collection)
    await qdrant.delete_collection(other)
