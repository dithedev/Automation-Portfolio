"""Exercise multi-part retrieve, assessment, and grounded ask with fake LLM."""

from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from qdrant_client import AsyncQdrantClient

from app.api.mapping import map_ask_result
from app.config import get_settings
from app.domain.enums import AnswerStatus
from app.indexing.embeddings import DenseEmbeddingService
from app.indexing.errors import IndexValidationError
from app.ingestion.tokenization import TiktokenTokenizer
from app.repositories.database import Database
from app.repositories.qdrant import QdrantIndexRepository, create_qdrant_client
from app.repositories.unit_of_work import UnitOfWork
from app.retrieval.models import SearchMode
from app.services.ask_pipeline import ask
from app.services.ingestion import IngestionOutcome, IngestionService
from app.services.query_pipeline import analyze_and_retrieve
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
) -> str:
    """Ingest a tiny corpus and return the collection name."""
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
    await embeddings.close()
    assert result.outcome is IngestionOutcome.BUILT
    assert result.collection_name
    return result.collection_name


@pytest.mark.asyncio
async def test_multipart_attribution_and_ask(
    database: Database,
    qdrant: AsyncQdrantClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two-part analysis attributes hits; ask publishes grounded citations."""
    source = tmp_path / "kb"
    source.mkdir()
    (source / "plans-overview.md").write_text(_DOC, encoding="utf-8")
    alias = f"test_alias_{uuid4().hex}"
    corpus_name = f"ask-{uuid4()}"
    collection = await _publish(
        database,
        qdrant,
        source,
        alias=alias,
        corpus_name=corpus_name,
    )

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

    from app.services import ask_pipeline as ask_mod
    from app.services import query_pipeline as query_mod

    monkeypatch.setattr(ask_mod, "_llm_provider", lambda _settings: StubLlmProvider())
    monkeypatch.setattr(query_mod, "_llm_provider", lambda _settings: StubLlmProvider())

    trace = await analyze_and_retrieve(
        "What is the Team annual payment of USD 240 and the yearly collection?",
        corpus_name=corpus_name,
        settings=settings,
        database=database,
        index=index,
        embeddings=embeddings,
    )
    assert trace.part_traces or trace.fused_hits or trace.packed.items
    if trace.fused_hits:
        assert any(hit.part_id for hit in trace.fused_hits)

    result = await ask(
        "What is the Team annual payment of USD 240?",
        corpus_name=corpus_name,
        settings=settings,
        database=database,
        index=index,
        embeddings=embeddings,
        mode=SearchMode.HYBRID,
    )
    assert result.answer.status is not AnswerStatus.ERROR
    if result.answer.claims:
        assert result.answer.grounded is True
        assert all(claim.sources for claim in result.answer.claims)

    greeting = await ask(
        "Thanks",
        corpus_name=corpus_name,
        settings=settings,
        database=database,
        index=index,
        embeddings=embeddings,
    )
    assert greeting.answer.status is AnswerStatus.INTERACTION
    assert greeting.answer.grounded is False

    await embeddings.close()
    await qdrant.delete_collection(collection)
    await index.remove_alias(alias)


@pytest.mark.asyncio
async def test_provider_failure_is_error_not_abstention(
    database: Database,
    qdrant: AsyncQdrantClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Provider failures surface as error, never masked as abstained."""
    source = tmp_path / "kb"
    source.mkdir()
    (source / "plans-overview.md").write_text(_DOC, encoding="utf-8")
    alias = f"test_alias_{uuid4().hex}"
    corpus_name = f"ask-err-{uuid4()}"
    collection = await _publish(
        database,
        qdrant,
        source,
        alias=alias,
        corpus_name=corpus_name,
    )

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

    from app.services import ask_pipeline as ask_mod

    class _Failing(StubLlmProvider):
        """Force every structured LLM call to raise a provider error."""

        async def parse(self, **kwargs):  # type: ignore[no-untyped-def]
            """Raise a technical failure instead of returning a schema object."""
            raise IndexValidationError("answer_provider_failed")

    monkeypatch.setattr(ask_mod, "_llm_provider", lambda _settings: _Failing())
    result = await ask(
        "What is the Team annual payment?",
        corpus_name=corpus_name,
        settings=settings,
        database=database,
        index=index,
        embeddings=embeddings,
    )
    assert result.answer.status is AnswerStatus.ERROR
    assert result.answer.status.value != AnswerStatus.ABSTAINED.value
    assert "analysis_provider_error" in result.answer.trace_notes

    await embeddings.close()
    await qdrant.delete_collection(collection)
    await index.remove_alias(alias)


@pytest.mark.asyncio
async def test_ask_schema_failure_publishes_typed_soft_error(
    database: Database,
    qdrant: AsyncQdrantClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Intentional E05 path: SCHEMA_FAILURE becomes HTTP-mappable soft ERROR."""
    source = tmp_path / "kb"
    source.mkdir()
    (source / "plans-overview.md").write_text(_DOC, encoding="utf-8")
    alias = f"test_alias_{uuid4().hex}"
    corpus_name = f"ask-soft-{uuid4()}"
    collection = await _publish(
        database,
        qdrant,
        source,
        alias=alias,
        corpus_name=corpus_name,
    )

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

    from app.failures import FailureReason, FailureStage, structured_failure
    from app.services import ask_pipeline as ask_mod

    class _SchemaFail(StubLlmProvider):
        """Raise typed schema failure on every structured call."""

        async def parse(self, **kwargs):  # type: ignore[no-untyped-def]
            """Fail closed with SCHEMA_FAILURE."""
            del kwargs
            raise structured_failure(
                stage=FailureStage.PROVIDER,
                reason=FailureReason.SCHEMA_FAILURE,
                retryable=False,
                provider_attempts=1,
            )

    monkeypatch.setattr(ask_mod, "_llm_provider", lambda _settings: _SchemaFail())
    result = await ask(
        "What is the blue widget capacity?",
        corpus_name=corpus_name,
        settings=settings,
        database=database,
        index=index,
        embeddings=embeddings,
    )
    assert result.answer.status is AnswerStatus.ERROR
    assert "analysis_provider_error" in result.answer.trace_notes
    assert "failure:schema_failure" in result.answer.trace_notes
    assert "analysis_attempts:2" in result.answer.trace_notes
    assert "analysis_contract_retry:schema_failure" in result.answer.trace_notes
    assert result.answer.failure_stage == "analysis"
    assert result.answer.failure_reason_code == "schema_failure"
    assert result.answer.failure_retryable is False
    assert result.answer.provider_attempts == 1
    assert result.answer.llm_calls >= 2
    mapped = map_ask_result(result, request_id="soft-err")
    assert mapped.status == "error"
    assert mapped.reason_code == "TECHNICAL_ERROR"
    assert "ValidationError" not in mapped.answer
    assert "analysis_attempts" not in mapped.model_dump()

    await embeddings.close()
    await qdrant.delete_collection(collection)
    await index.remove_alias(alias)
