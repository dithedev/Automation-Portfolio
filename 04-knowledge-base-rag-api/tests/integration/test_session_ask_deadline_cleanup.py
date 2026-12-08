"""Session ask reservation cleanup on cancel/deadline and revision recovery."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
import sqlalchemy as sa
from qdrant_client import AsyncQdrantClient

from app.api.errors import ApiError
from app.api.routes.ask import _deadline_api_error
from app.config import get_settings
from app.domain.enums import AnswerStatus, TurnStatus
from app.domain.errors import StorageConflict
from app.indexing.embeddings import DenseEmbeddingService
from app.ingestion.tokenization import TiktokenTokenizer
from app.observability.ask_request_context import (
    begin_ask_side_channel,
    clear_ask_side_channel,
    get_ask_side_channel,
)
from app.observability.latency import (
    LatencyReasonCode,
    LatencyRecorder,
    StageName,
    StageOutcome,
)
from app.providers.deadline import set_deadline_clock
from app.providers.retry import DeadlineClock, DeadlineExceededError
from app.repositories.database import Database
from app.repositories.qdrant import QdrantIndexRepository, create_qdrant_client
from app.repositories.tables import turns
from app.repositories.unit_of_work import UnitOfWork
from app.services.answer_schemas import CoverageSummary, PublishedAnswer
from app.services.ask_pipeline import AskResult
from app.services.conversations import ConversationService
from tests.support.stub_embeddings import StubEmbeddingProvider
from tests.support.stub_llm import StubLlmProvider

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _hash(value: str) -> str:
    """Return a sha256 hex digest for idempotency request hashes."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _stub_ask_result() -> AskResult:
    """Minimal AskResult so cleanup tests avoid corpus ingest."""
    return AskResult(
        answer=PublishedAnswer(
            status=AnswerStatus.ANSWERED,
            grounded=True,
            claims=(),
            coverage=CoverageSummary(answered_parts=1, total_parts=1),
            llm_calls=1,
            trace_notes=("stub_ask",),
        ),
        analysis=None,
        retrieval=None,
        assessment=None,
    )


@pytest_asyncio.fixture
async def qdrant() -> AsyncIterator[AsyncQdrantClient]:
    """Provide the configured Qdrant client."""
    settings = get_settings()
    client = create_qdrant_client(
        str(settings.qdrant_url),
        settings.qdrant_timeout_seconds,
    )
    try:
        yield client
    finally:
        await client.close()


def _service(database: Database, qdrant: AsyncQdrantClient) -> ConversationService:
    """Wire ConversationService with stub embeddings/LLM and high summary triggers."""
    settings = get_settings().model_copy(
        update={
            "summary_trigger_turns": 10_000,
            "summary_trigger_tokens": 10_000_000,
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
    return ConversationService(
        settings=settings,
        database=database,
        index=QdrantIndexRepository(qdrant),
        embeddings=embeddings,
        llm=StubLlmProvider(),
    )


async def _session_turn_row(database: Database, session_id: UUID) -> dict[str, Any]:
    """Load the single turn row for a session."""
    async with database.engine.connect() as connection:
        row = (
            (await connection.execute(sa.select(turns).where(turns.c.session_id == session_id)))
            .mappings()
            .one()
        )
    return dict(row)


async def _session_revision(database: Database, session_id: UUID, client_id: str) -> int:
    """Read current session revision through the repository lock path."""
    async with UnitOfWork(database.sessions) as work:
        session = await work.sessions.lock(session_id, client_id)
        await work.commit()
    return session.revision


@pytest.mark.asyncio
async def test_cancel_after_reserve_finishes_failed_and_allows_recovery(
    database: Database,
    qdrant: AsyncQdrantClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancelled ask after reserve must not leave orphan PENDING; revision advances."""
    service = _service(database, qdrant)
    started = asyncio.Event()

    async def _hang(*_args: object, **_kwargs: object) -> object:
        """Block until cancelled so the test can cancel mid-ask."""
        started.set()
        await asyncio.sleep(3600)
        return _stub_ask_result()

    monkeypatch.setattr("app.services.conversations.ask", _hang)
    client_id = f"cancel-{uuid4().hex}"
    session, token = await service.create_session(client_id)
    task = asyncio.create_task(
        service.ask(
            client_id=client_id,
            token=token,
            session_id=session.id,
            client_turn_id=f"ask-{uuid4().hex}",
            expected_revision=0,
            question="What is documented?",
            answer_language="en",
            request_id=str(uuid4()),
        )
    )
    await asyncio.wait_for(started.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    row = await _session_turn_row(database, session.id)
    assert TurnStatus(row["status"]) is TurnStatus.FAILED
    assert row["sequence"] == 1
    revision = await _session_revision(database, session.id, client_id)
    assert revision == 1

    with pytest.raises(StorageConflict):
        async with UnitOfWork(database.sessions) as work:
            await work.idempotency.reserve(
                session.id,
                client_id,
                f"stale-{uuid4().hex}",
                _hash("stale"),
                0,
            )

    monkeypatch.setattr(
        "app.services.conversations.ask",
        AsyncMock(return_value=_stub_ask_result()),
    )
    outcome = await service.ask(
        client_id=client_id,
        token=token,
        session_id=session.id,
        client_turn_id=f"recover-{uuid4().hex}",
        expected_revision=1,
        question="What is documented?",
        answer_language="en",
        request_id=str(uuid4()),
    )
    assert (
        outcome.response.status == AnswerStatus.ANSWERED.value
        or outcome.response.status == "answered"
    )
    assert outcome.session.revision == 2


@pytest.mark.asyncio
async def test_expired_deadline_before_inner_ask_finishes_failed(
    database: Database,
    qdrant: AsyncQdrantClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Expired shared clock blocks the answer stage and closes the reservation."""
    service = _service(database, qdrant)
    called = {"n": 0}

    async def _should_not_run(*_args: object, **_kwargs: object) -> object:
        """Fail the test path if inner ask is reached after deadline expiry."""
        called["n"] += 1
        return _stub_ask_result()

    monkeypatch.setattr("app.services.conversations.ask", _should_not_run)
    ticks = {"t": 0.0}
    clock = DeadlineClock(deadline_seconds=1.0, _now=lambda: ticks["t"])
    clock.start()
    ticks["t"] = 2.0
    set_deadline_clock(clock)
    client_id = f"deadline-{uuid4().hex}"
    try:
        session, token = await service.create_session(client_id)
        with pytest.raises(DeadlineExceededError):
            await service.ask(
                client_id=client_id,
                token=token,
                session_id=session.id,
                client_turn_id=f"ask-{uuid4().hex}",
                expected_revision=0,
                question="What is documented?",
                answer_language="en",
                request_id=str(uuid4()),
            )
        assert called["n"] == 0
        row = await _session_turn_row(database, session.id)
        assert TurnStatus(row["status"]) is TurnStatus.FAILED
        assert await _session_revision(database, session.id, client_id) == 1
    finally:
        set_deadline_clock(None)


@pytest.mark.asyncio
async def test_forced_timeout_persists_stage_evidence_and_confirmed_revision(
    database: Database,
    qdrant: AsyncQdrantClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Forced wait_for cancel must leave stage evidence + confirmed 504 revision."""
    service = _service(database, qdrant)
    started = asyncio.Event()
    request_id = str(uuid4())
    trace_dir = tmp_path / "tmp" / "qa-latency"
    trace_dir.mkdir(parents=True)
    monkeypatch.setenv("MANUAL_QA_TRACE_DIR", str(trace_dir))

    async def _hang_mid_stage(
        *_args: object,
        latency: LatencyRecorder | None = None,
        **kwargs: object,
    ) -> object:
        """Block inside a known stage so cancel records an in-flight failure."""
        started.set()
        if latency is not None:
            with latency.span(StageName.DIRECT_GROUNDED):
                await asyncio.sleep(3600)
        else:
            await asyncio.sleep(3600)
        return _stub_ask_result()

    monkeypatch.setattr("app.services.conversations.ask", _hang_mid_stage)
    client_id = f"obs-cancel-{uuid4().hex}"
    begin_ask_side_channel()
    try:
        session, token = await service.create_session(client_id)
        task = asyncio.create_task(
            service.ask(
                client_id=client_id,
                token=token,
                session_id=session.id,
                client_turn_id=f"ask-{uuid4().hex}",
                expected_revision=0,
                question="What is documented?",
                answer_language="en",
                request_id=request_id,
            )
        )
        await asyncio.wait_for(started.wait(), timeout=5)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(task, timeout=0.05)
        # Allow cancel cleanup to finish if wait_for raced the shield.
        if not task.done():
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        side = get_ask_side_channel()
        assert side is not None
        assert side.cleanup_confirmed is True
        assert side.session_revision == 1
        assert side.last_latency_trace is not None
        stages = side.last_latency_trace.stages
        assert any(item.outcome is StageOutcome.SUCCESS for item in stages)
        cancelled = [
            item
            for item in stages
            if item.stage is StageName.DIRECT_GROUNDED
            and item.outcome is StageOutcome.FAILED
            and item.reason_code is LatencyReasonCode.CANCELLED
        ]
        assert cancelled, "in-flight DIRECT_GROUNDED must close as cancelled"

        latency_path = trace_dir / f"{request_id}.latency.json"
        assert latency_path.is_file()
        payload = json.loads(latency_path.read_text(encoding="utf-8"))
        assert payload["request_id"] == request_id
        assert payload["latency"]["stages"]

        err = _deadline_api_error(request_id=request_id)
        assert isinstance(err, ApiError)
        assert err.status_code == 504
        assert err.session == {"id": str(session.id), "revision": 1}

        monkeypatch.setattr(
            "app.services.conversations.ask",
            AsyncMock(return_value=_stub_ask_result()),
        )
        outcome = await service.ask(
            client_id=client_id,
            token=token,
            session_id=session.id,
            client_turn_id=f"recover-{uuid4().hex}",
            expected_revision=1,
            question="What is documented?",
            answer_language="en",
            request_id=str(uuid4()),
        )
        assert outcome.session.revision == 2
    finally:
        clear_ask_side_channel()


@pytest.mark.asyncio
async def test_deadline_error_omits_session_without_confirmed_cleanup() -> None:
    """504 must not advertise revision when finish(failed=True) did not confirm."""
    begin_ask_side_channel()
    try:
        side = get_ask_side_channel()
        assert side is not None
        side.session_id = uuid4()
        side.session_revision = 7
        side.cleanup_confirmed = False
        err = _deadline_api_error(request_id=str(uuid4()))
        assert err.session is None
        await asyncio.sleep(0)
    finally:
        clear_ask_side_channel()
