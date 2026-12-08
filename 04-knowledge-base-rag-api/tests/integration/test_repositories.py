"""Verify durable commits, scoped evidence, immutability, and conversation storage."""

import asyncio
import hashlib
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.domain.enums import GenerationStatus, MessageRole, TurnStatus
from app.domain.errors import ScopeNotFound, StorageConflict
from app.domain.models import Chunk, Document, GenerationScope, Section
from app.repositories.database import Database
from app.repositories.unit_of_work import UnitOfWork
from tests.integration.conftest import execute_probe

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _hash(value: str) -> str:
    """Create a reproducible SHA-256 digest for exact test source material."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


async def _source(database: Database) -> tuple[GenerationScope, Document, Chunk]:
    """Build a source graph containing a Unicode span and both chunk levels."""
    content = "Policy - €24.\nAnnual: €240."
    now = datetime.now(UTC)
    async with UnitOfWork(database.sessions) as work:
        corpus = await work.corpora.create(f"corpus-{uuid4()}")
        generation = await work.generations.create(
            corpus.id, _hash(str(uuid4())), f"collection-{uuid4()}"
        )
        scope = GenerationScope(corpus_id=corpus.id, generation_id=generation.id)
        document = await work.documents.add(
            Document(
                **scope.model_dump(),
                id=uuid4(),
                document_id="policy",
                version="1",
                title="Policy",
                status="active",
                authority="canonical",
                effective_from=now,
                effective_to=None,
                raw_bytes=content.encode(),
                canonical_text=content,
                content_hash=_hash(content),
                created_at=now,
            )
        )
        section = await work.documents.add_section(
            Section(
                **scope.model_dump(),
                id=uuid4(),
                document_row_id=document.id,
                anchor="policy",
                ordinal=0,
                start_offset=0,
                end_offset=len(content),
            )
        )
        parent = await work.chunks.add(
            Chunk(
                **scope.model_dump(),
                id=uuid4(),
                document_row_id=document.id,
                section_id=section.id,
                parent_chunk_id=None,
                kind="parent",
                start_offset=0,
                end_offset=len(content),
                text=content,
                content_hash=_hash(content),
                token_count=12,
                created_at=now,
            )
        )
        child = await work.chunks.add(
            parent.model_copy(
                update={
                    "id": uuid4(),
                    "parent_chunk_id": parent.id,
                    "kind": "child",
                    "end_offset": 13,
                    "text": content[:13],
                    "content_hash": _hash(content[:13]),
                }
            )
        )
        await work.commit()
    return scope, document, child


async def test_unit_of_work_commit_and_implicit_rollback(database: Database) -> None:
    """Persist explicit commits and discard otherwise successful uncommitted writes."""
    async with UnitOfWork(database.sessions) as work:
        committed = await work.corpora.create("committed")
        await work.commit()
    async with UnitOfWork(database.sessions) as work:
        rolled_back = await work.corpora.create("rolled-back")
    async with UnitOfWork(database.sessions) as work:
        assert await work.corpora.get(committed.id) == committed
        with pytest.raises(ScopeNotFound):
            await work.corpora.get(rolled_back.id)


async def test_exception_rolls_back_all_repositories(database: Database) -> None:
    """Discard an entire graph when a later operation fails before commit."""
    with pytest.raises(RuntimeError, match="abort"):
        async with UnitOfWork(database.sessions) as work:
            corpus = await work.corpora.create("abort")
            await work.generations.create(corpus.id, _hash("abort"), "abort")
            raise RuntimeError("abort")
    async with UnitOfWork(database.sessions) as work:
        with pytest.raises(ScopeNotFound):
            await work.corpora.get(corpus.id)


async def test_exact_source_roundtrip_and_scope_isolation(database: Database) -> None:
    """Preserve Unicode bytes and reject foreign generation evidence identifiers."""
    scope, document, chunk = await _source(database)
    foreign = scope.model_copy(update={"generation_id": uuid4()})
    async with UnitOfWork(database.sessions) as work:
        assert await work.documents.get(scope, document.id) == document
        assert await work.chunks.get(scope, chunk.id) == chunk
        assert await work.documents.list_page(foreign) == []
        assert await work.documents.list_page(scope, after_id=document.id) == []
        assert await work.chunks.list_for_section(scope, chunk.section_id)
        with pytest.raises(ScopeNotFound):
            await work.chunks.get(foreign, chunk.id)
        with pytest.raises(ScopeNotFound):
            await work.documents.get(foreign, document.id)


async def test_cross_corpus_and_document_fk_rejected(database: Database) -> None:
    """Reject forged generation and section scopes even through direct SQL writes."""
    scope, document, chunk = await _source(database)
    async with UnitOfWork(database.sessions) as work:
        corpus = await work.corpora.create("other")
        await work.commit()
    with pytest.raises(IntegrityError):
        await execute_probe(
            database,
            "INSERT INTO generation_documents SELECT gen_random_uuid(), :corpus, "
            "generation_id, document_id, version, title, status, authority, "
            "effective_from, effective_to, raw_bytes, canonical_text, content_hash, "
            "created_at FROM generation_documents WHERE id=:id",
            corpus=corpus.id,
            id=document.id,
        )
    with pytest.raises(IntegrityError):
        await execute_probe(
            database,
            "INSERT INTO chunks SELECT gen_random_uuid(), corpus_id, generation_id, "
            ":doc, section_id, parent_chunk_id, kind, start_offset, end_offset, text, "
            "content_hash, token_count, created_at FROM chunks WHERE id=:id",
            doc=uuid4(),
            id=chunk.id,
        )
    assert scope.corpus_id != corpus.id


async def test_invalid_source_hash_and_span_rejected(database: Database) -> None:
    """Check hash guards and canonical spans independently of application validation."""
    scope, document, chunk = await _source(database)
    async with UnitOfWork(database.sessions) as work:
        with pytest.raises(ValueError):
            await work.documents.add(
                document.model_copy(update={"id": uuid4(), "content_hash": _hash("wrong")})
            )
        with pytest.raises(ValueError):
            await work.chunks.add(
                chunk.model_copy(update={"id": uuid4(), "content_hash": _hash("wrong")})
            )
    with pytest.raises(IntegrityError):
        await execute_probe(
            database,
            "INSERT INTO chunks SELECT gen_random_uuid(), corpus_id, generation_id, "
            "document_row_id, section_id, parent_chunk_id, kind, start_offset, 9999, "
            "text, content_hash, token_count, created_at FROM chunks WHERE id=:id",
            id=chunk.id,
        )
    async with UnitOfWork(database.sessions) as work:
        assert await work.documents.get(scope, document.id)


async def test_publication_and_retired_sources_stay_immutable(database: Database) -> None:
    """Move a canonical pointer atomically and retain earlier source material."""
    scope, document, chunk = await _source(database)
    async with UnitOfWork(database.sessions) as work:
        await work.generations.mark_validated(scope)
        await work.generations.publish(scope)
        await work.commit()
    for sql, record_id in [
        ("UPDATE generation_documents SET title='forged' WHERE id=:id", document.id),
        ("DELETE FROM chunks WHERE id=:id", chunk.id),
    ]:
        with pytest.raises(IntegrityError):
            await execute_probe(database, sql, id=record_id)
    async with UnitOfWork(database.sessions) as work:
        next_generation = await work.generations.create(scope.corpus_id, _hash("second"), "second")
        next_scope = GenerationScope(corpus_id=scope.corpus_id, generation_id=next_generation.id)
        await work.generations.mark_validated(next_scope)
        await work.generations.publish(next_scope)
        await work.commit()
    async with UnitOfWork(database.sessions) as work:
        assert (await work.corpora.get(scope.corpus_id)).active_generation_id == next_generation.id
        assert (await work.generations.get(scope)).status == GenerationStatus.RETIRED
        assert await work.documents.get(scope, document.id) == document
    with pytest.raises(IntegrityError):
        await execute_probe(
            database, "DELETE FROM generation_documents WHERE id=:id", id=document.id
        )


async def test_building_generation_cannot_be_published(database: Database) -> None:
    """Require validation and reject direct pointer corruption at commit time."""
    scope, _, _ = await _source(database)
    async with UnitOfWork(database.sessions) as work:
        with pytest.raises(StorageConflict):
            await work.generations.publish(scope)
    with pytest.raises(IntegrityError):
        await execute_probe(
            database,
            "UPDATE corpora SET active_generation_id=:generation WHERE id=:corpus",
            generation=scope.generation_id,
            corpus=scope.corpus_id,
        )


async def test_session_replay_hash_conflict_and_history(database: Database) -> None:
    """Replay an exact response while protecting transcript and session isolation."""
    async with UnitOfWork(database.sessions) as work:
        session = await work.sessions.create("client", _hash("secret"))
        turn = await work.idempotency.reserve(session.id, "client", "turn-1", _hash("question"), 0)
        user = await work.messages.append(
            session.id, "client", turn.id, MessageRole.USER, "Exact original question"
        )
        await work.messages.append(
            session.id, "client", turn.id, MessageRole.ASSISTANT, "Exact original response"
        )
        completed = await work.idempotency.finish(
            session.id, "client", turn.id, {"answer": "€24", "sources": ["S1"]}
        )
        summary = await work.summaries.add_validated(
            session.id, "client", 1, "1", {"message_id": str(user.id)}
        )
        await work.commit()
    async with UnitOfWork(database.sessions) as work:
        assert (await work.sessions.authenticate("client", _hash("secret"))).id == session.id
        replay = await work.idempotency.reserve(
            session.id, "client", "turn-1", _hash("question"), 0
        )
        assert replay == completed
        assert replay.status == TurnStatus.COMPLETED
        assert (await work.idempotency.get(session.id, "client", "turn-1")).turn_id == turn.id
        assert (await work.messages.list_completed(session.id, "client"))[0] == user
        assert await work.summaries.latest(session.id, "client") == summary
        with pytest.raises(StorageConflict):
            await work.idempotency.reserve(session.id, "client", "turn-1", _hash("different"), 1)
        with pytest.raises(ScopeNotFound):
            await work.messages.get(session.id, "foreign-client", user.id)
        with pytest.raises(StorageConflict):
            await work.summaries.add_validated(session.id, "client", 1, "1", {})
    async with UnitOfWork(database.sessions) as work:
        assert not await work.sessions.delete(session.id, "foreign-client")
        assert await work.sessions.delete(session.id, "client")
        await work.commit()
    async with database.engine.connect() as connection:
        for table in ["turns", "messages", "conversation_summaries", "idempotency_records"]:
            assert (
                await connection.scalar(
                    text(f"SELECT count(*) FROM {table} WHERE session_id=:id"), {"id": session.id}
                )
                == 0
            )


async def test_pending_turn_and_revision_conflicts(database: Database) -> None:
    """Reject concurrent submissions and release a session after explicit failure."""
    async with UnitOfWork(database.sessions) as work:
        session = await work.sessions.create("client", _hash("pending"))
        turn = await work.idempotency.reserve(session.id, "client", "first", _hash("first"), 0)
        await work.commit()
    async with UnitOfWork(database.sessions) as work:
        with pytest.raises(StorageConflict):
            await work.idempotency.reserve(session.id, "client", "second", _hash("second"), 1)
        with pytest.raises(StorageConflict):
            await work.idempotency.reserve(session.id, "client", "first", _hash("first"), 0)
        await work.idempotency.finish(
            session.id, "client", turn.id, {"error": "cancelled"}, failed=True
        )
        await work.commit()
    async with UnitOfWork(database.sessions) as work:
        with pytest.raises(StorageConflict):
            await work.idempotency.reserve(session.id, "client", "second", _hash("second"), 0)
        next_turn = await work.idempotency.reserve(
            session.id, "client", "second", _hash("second"), 1
        )
        assert next_turn.sequence == 2
        await work.commit()


async def test_two_transactions_cannot_reserve_same_session(database: Database) -> None:
    """Exercise real row locking and uniqueness with independent connections."""
    async with UnitOfWork(database.sessions) as work:
        session = await work.sessions.create("client", _hash("concurrent"))
        await work.commit()

    async def reserve(key: str) -> str:
        """Run one reservation in its own independent short-lived transaction."""
        async with UnitOfWork(database.sessions) as work:
            try:
                await work.idempotency.reserve(session.id, "client", key, _hash(key), 0)
                await work.commit()
                return "reserved"
            except StorageConflict:
                return "conflict"

    results = await asyncio.gather(reserve("a"), reserve("b"))
    assert sorted(results) == ["conflict", "reserved"]


async def test_expired_sessions_and_bounded_purge(database: Database) -> None:
    """Reject expired credentials and remove only the configured batch size."""
    async with UnitOfWork(database.sessions) as work:
        expired = await work.sessions.create("client", _hash("expired"))
        await work.sessions.create("client", _hash("live"))
        await work.commit()
    await execute_probe(
        database,
        "UPDATE sessions SET idle_expires_at=now() - interval '1 second' WHERE id=:id",
        id=expired.id,
    )
    async with UnitOfWork(database.sessions) as work:
        with pytest.raises(ScopeNotFound):
            await work.sessions.authenticate("client", _hash("expired"))
        assert await work.sessions.purge_expired(1) == 1
        assert (await work.sessions.authenticate("client", _hash("live"))).client_id == "client"
        await work.commit()


async def test_ingestion_prompt_and_evaluation_provenance(database: Database) -> None:
    """Keep operational metadata separately scoped from indexed product text."""
    scope, _, _ = await _source(database)
    async with UnitOfWork(database.sessions) as work:
        run = await work.ingestion_runs.start(scope.corpus_id, scope.generation_id)
        finished = await work.ingestion_runs.finish(scope.corpus_id, run.id, {"documents": 1})
        assert finished.finished_at is not None
        prompt = await work.prompt_versions.add("answer", "1", _hash("prompt"))
        assert prompt.version == "1"
        evaluation = await work.evaluation_runs.add(
            scope, _hash("dataset"), {"provider": "fake"}, {"cases": 1}
        )
        assert await work.evaluation_runs.get(scope, evaluation.id) == evaluation
        await work.commit()


async def test_messages_cannot_be_edited_or_deleted(database: Database) -> None:
    """Enforce append-only transcript protection even for direct SQL operations."""
    async with UnitOfWork(database.sessions) as work:
        session = await work.sessions.create("client", _hash("transcript"))
        turn = await work.idempotency.reserve(session.id, "client", "first", _hash("input"), 0)
        message = await work.messages.append(
            session.id, "client", turn.id, MessageRole.USER, "original"
        )
        await work.commit()
    for sql in [
        "UPDATE messages SET content='forged' WHERE id=:id",
        "DELETE FROM messages WHERE id=:id",
    ]:
        with pytest.raises(IntegrityError):
            await execute_probe(database, sql, id=message.id)
