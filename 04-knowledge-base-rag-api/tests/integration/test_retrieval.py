"""Exercise hybrid retrieval against a published generation with fake embeddings."""

from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from qdrant_client import AsyncQdrantClient

from app.config import get_settings
from app.indexing.embeddings import DenseEmbeddingService
from app.ingestion.tokenization import TiktokenTokenizer
from app.repositories.database import Database
from app.repositories.qdrant import QdrantIndexRepository, create_qdrant_client
from app.repositories.unit_of_work import UnitOfWork
from app.retrieval.models import SearchMode
from app.retrieval.query_cache import QueryEmbeddingLRU
from app.services.ingestion import IngestionOutcome, IngestionService
from app.services.query_pipeline import analyze_and_retrieve
from app.services.retrieval import RetrievalService
from app.understanding.service import QueryAnalysisService
from tests.support.stub_embeddings import StubEmbeddingProvider
from tests.support.stub_llm import StubLlmProvider

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_DOC = """---
document_id: plans-overview
title: Plans overview
language: en
version: '1.0'
status: active
effective_from: 2026-01-01T00:00:00Z
effective_to: null
updated_at: 2026-01-01T00:00:00Z
authority: canonical
topics: [plans, billing]
supersedes: null
---
# Plans overview

## Plan table

| Plan | Annual payment |
|---|---:|
| Team | USD 240 |

The annual Team payment is collected once as USD 240.
"""


@pytest_asyncio.fixture
async def qdrant() -> AsyncIterator[AsyncQdrantClient]:
    """Provide the configured Qdrant service."""
    settings = get_settings()
    client = create_qdrant_client(
        str(settings.qdrant_url),
        settings.qdrant_timeout_seconds,
    )
    try:
        yield client
    finally:
        await client.close()


async def _publish(
    database: Database,
    qdrant: AsyncQdrantClient,
    source: Path,
    *,
    alias: str,
    corpus_name: str,
) -> tuple[RetrievalService, str]:
    """Ingest a tiny corpus and return a retrieval service bound to its alias."""
    settings = get_settings()
    provider = StubEmbeddingProvider()
    dimensions = 8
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
    ingest = IngestionService(
        lambda: UnitOfWork(database.sessions),
        index,
        embeddings,
        active_alias=alias,
        collection_prefix=f"test_{uuid4().hex[:8]}",
        embedding_model=settings.embedding_model,
        embedding_dimensions=dimensions,
        answer_model=settings.openai_model,
    )
    result = await ingest.ingest(source, corpus_name=corpus_name)
    assert result.outcome is IngestionOutcome.BUILT
    assert result.collection_name is not None

    retrieval = RetrievalService(
        lambda: UnitOfWork(database.sessions),
        index,
        embeddings,
        TiktokenTokenizer(),
        active_alias=alias,
        dense_prefetch=10,
        sparse_prefetch=10,
        fused_limit=10,
        exact_dense=True,
        expand_neighbors=1,
        include_parent=True,
        evidence_token_budget=2000,
        query_cache=QueryEmbeddingLRU(max_size=32, ttl_seconds=60),
        embedding_model=settings.embedding_model,
        embedding_dimensions=dimensions,
    )
    return retrieval, result.collection_name


async def test_hybrid_retrieve_hydrates_published_chunks(
    database: Database,
    qdrant: AsyncQdrantClient,
    tmp_path: Path,
) -> None:
    """Publish one document and retrieve packed canonical evidence."""
    source = tmp_path / "kb"
    source.mkdir()
    (source / "plans-overview.md").write_text(_DOC, encoding="utf-8")
    alias = f"test_alias_{uuid4().hex}"
    corpus_name = f"retrieve-{uuid4()}"
    service, collection = await _publish(
        database,
        qdrant,
        source,
        alias=alias,
        corpus_name=corpus_name,
    )

    trace = await service.retrieve(
        "What is the Team annual payment of USD 240?",
        corpus_name=corpus_name,
        mode=SearchMode.HYBRID,
    )
    assert trace.collection_name == collection
    assert trace.fused_hits
    assert trace.packed.items
    assert any(item.hit.document_id == "plans-overview" for item in trace.packed.items)

    sparse = await service.retrieve(
        "USD 240 annual payment",
        corpus_name=corpus_name,
        mode=SearchMode.SPARSE,
    )
    assert sparse.fused_hits

    dense = await service.retrieve(
        "Team annual payment",
        corpus_name=corpus_name,
        mode=SearchMode.DENSE,
    )
    assert dense.fused_hits

    await qdrant.delete_collection(collection)
    await QdrantIndexRepository(qdrant).remove_alias(alias)


async def test_analyze_and_retrieve_with_stub_llm(
    database: Database,
    qdrant: AsyncQdrantClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run query analysis and retrieval with offline stubs."""
    source = tmp_path / "kb"
    source.mkdir()
    (source / "plans-overview.md").write_text(_DOC, encoding="utf-8")
    alias = f"test_alias_{uuid4().hex}"
    corpus_name = f"analyze-{uuid4()}"
    service, collection = await _publish(
        database,
        qdrant,
        source,
        alias=alias,
        corpus_name=corpus_name,
    )
    del service

    settings = get_settings().model_copy(
        update={
            "qdrant_active_alias": alias,
            "embedding_dimensions": 8,
            "default_corpus_name": corpus_name,
        }
    )
    embeddings = DenseEmbeddingService(
        StubEmbeddingProvider(),
        TiktokenTokenizer(),
        model=settings.embedding_model,
        dimensions=8,
        batch_size=8,
        max_input_tokens=8192,
        max_batch_tokens=100000,
    )
    index = QdrantIndexRepository(qdrant)

    from app.services import query_pipeline as query_mod

    monkeypatch.setattr(query_mod, "_llm_provider", lambda _settings: StubLlmProvider())

    analyzer = QueryAnalysisService(StubLlmProvider(), model=settings.openai_model)
    analysis, _budget = await analyzer.analyze("Какой annual payment у Team, USD 240?")
    assert analysis.detected_language == "ru"
    assert any(query.language == "en" for part in analysis.parts for query in part.search_queries)

    trace = await analyze_and_retrieve(
        "What is the Team annual payment of USD 240?",
        corpus_name=corpus_name,
        settings=settings,
        database=database,
        index=index,
        embeddings=embeddings,
    )
    assert trace.packed.items or trace.fused_hits

    greeting = await analyze_and_retrieve(
        "Thanks",
        corpus_name=corpus_name,
        settings=settings,
        database=database,
        index=index,
        embeddings=embeddings,
    )
    assert greeting.packed.discarded == ("analysis_skip_retrieval",)

    await embeddings.close()
    await qdrant.delete_collection(collection)
    await index.remove_alias(alias)
