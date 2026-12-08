"""Integration coverage for summary publish, fallback, rebuild, and leakage."""

import hashlib
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from qdrant_client import AsyncQdrantClient

from app.config import Settings, get_settings
from app.constants import SUMMARY_SCHEMA_VERSION
from app.conversation.schemas import ConversationSummaryContent, ProvenancedSlot, SlotPolarity
from app.domain.enums import AnswerStatus, MessageRole
from app.domain.errors import ScopeNotFound
from app.indexing.embeddings import DenseEmbeddingService
from app.ingestion.tokenization import TiktokenTokenizer
from app.repositories.database import Database
from app.repositories.qdrant import QdrantIndexRepository, create_qdrant_client
from app.repositories.unit_of_work import UnitOfWork
from app.services.answer_schemas import CoverageSummary, PublishedAnswer
from app.services.ask_pipeline import AskResult
from app.services.conversations import ConversationService
from tests.support.stub_embeddings import StubEmbeddingProvider
from tests.support.stub_llm import StubLlmProvider

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _hash(value: str) -> str:
    """Return a 64-character sha256 hex digest for turn request hashes."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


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


def _stub_ask_result() -> AskResult:
    """Return a minimal AskResult so summary tests avoid corpus ingest."""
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


def _service(
    settings: Settings,
    database: Database,
    qdrant: AsyncQdrantClient,
    *,
    llm: StubLlmProvider | None = None,
    trigger_turns: int = 2,
) -> tuple[ConversationService, DenseEmbeddingService]:
    """Wire ConversationService with a stub LLM and lowered summary triggers."""
    embeddings = DenseEmbeddingService(
        StubEmbeddingProvider(),
        TiktokenTokenizer(),
        model=settings.embedding_model,
        dimensions=8,
        batch_size=8,
        max_input_tokens=8192,
        max_batch_tokens=100000,
    )
    service = ConversationService(
        settings=settings.model_copy(
            update={
                "summary_trigger_turns": trigger_turns,
                "summary_trigger_tokens": 50,
            }
        ),
        database=database,
        index=QdrantIndexRepository(qdrant),
        embeddings=embeddings,
        llm=llm or StubLlmProvider(),
    )
    return service, embeddings


async def _seed_completed_turns(
    database: Database,
    *,
    session_id: UUID,
    client_id: str,
    questions: list[str],
    start_revision: int = 0,
) -> None:
    """Create completed turns with user/assistant messages for summary windows."""
    async with UnitOfWork(database.sessions) as work:
        for index, question in enumerate(questions):
            turn = await work.idempotency.reserve(
                session_id,
                client_id,
                f"seed-{start_revision + index}-{uuid4().hex[:8]}",
                _hash(f"seed-{start_revision + index}-{question}"),
                start_revision + index,
            )
            await work.messages.append(session_id, client_id, turn.id, MessageRole.USER, question)
            await work.messages.append(
                session_id,
                client_id,
                turn.id,
                MessageRole.ASSISTANT,
                f"ack {index}",
            )
            await work.idempotency.finish(
                session_id,
                client_id,
                turn.id,
                {"answer": f"ack {index}"},
            )
        await work.commit()


@pytest.mark.asyncio
async def test_long_session_publishes_summary(
    database: Database,
    qdrant: AsyncQdrantClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Crossing the trigger publishes a validated summary before the next ask."""
    settings = get_settings()
    service, embeddings = _service(settings, database, qdrant)
    monkeypatch.setattr(
        "app.services.conversations.ask",
        AsyncMock(return_value=_stub_ask_result()),
    )
    client_id = f"sum-{uuid4().hex}"
    try:
        session, token = await service.create_session(client_id)
        await _seed_completed_turns(
            database,
            session_id=session.id,
            client_id=client_id,
            questions=[
                "I am on the Standard plan.",
                "I do not want Enterprise features.",
                "What is the monthly price?",
            ],
        )
        outcome = await service.ask(
            client_id=client_id,
            token=token,
            session_id=session.id,
            client_turn_id=f"ask-{uuid4().hex}",
            expected_revision=3,
            question="And on annual?",
            answer_language="en",
            request_id=str(uuid4()),
        )
        assert "summary_triggered" in outcome.summary_notes
        assert "summary_published" in outcome.summary_notes
        async with UnitOfWork(database.sessions) as work:
            latest = await work.summaries.latest(session.id, client_id)
            await work.commit()
        assert latest is not None
        assert latest.schema_version == SUMMARY_SCHEMA_VERSION
        assert latest.covered_through_sequence >= 3
    finally:
        await embeddings.close()


@pytest.mark.asyncio
async def test_invalid_summary_keeps_prior_and_query_path(
    database: Database,
    qdrant: AsyncQdrantClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rejected model output must not publish or displace the prior summary."""
    settings = get_settings()

    class BadSummaryLlm(StubLlmProvider):
        """Emit provenance-invalid summary candidates for rejection tests."""

        async def parse(self, **kwargs):  # type: ignore[no-untyped-def]
            """Return an invalid ConversationSummaryContent for the summary schema."""
            schema = kwargs["schema"]
            if schema is ConversationSummaryContent:
                return ConversationSummaryContent(
                    covered_through_sequence=99,
                    user_entities=(
                        ProvenancedSlot(
                            message_id=uuid4(),
                            quote="invented-quote",
                            text="assistant said refund approved",
                            polarity=SlotPolarity.ASSERTION,
                        ),
                    ),
                )
            return await super().parse(**kwargs)

    service, embeddings = _service(settings, database, qdrant, llm=BadSummaryLlm(), trigger_turns=0)
    monkeypatch.setattr(
        "app.services.conversations.ask",
        AsyncMock(return_value=_stub_ask_result()),
    )
    client_id = f"bad-{uuid4().hex}"
    try:
        session, token = await service.create_session(client_id)
        await _seed_completed_turns(
            database,
            session_id=session.id,
            client_id=client_id,
            questions=["First turn about Standard.", "Second turn about seats."],
        )
        async with UnitOfWork(database.sessions) as work:
            prior = await work.summaries.add_validated(
                session.id,
                client_id,
                1,
                SUMMARY_SCHEMA_VERSION,
                {
                    "schema_version": SUMMARY_SCHEMA_VERSION,
                    "covered_through_sequence": 1,
                    "active_topic": "prior",
                    "user_entities": [],
                    "user_conditions": [],
                    "unresolved_questions": [],
                    "referents": [],
                    "ambiguities": [],
                },
            )
            await work.commit()

        outcome = await service.ask(
            client_id=client_id,
            token=token,
            session_id=session.id,
            client_turn_id=f"ask-{uuid4().hex}",
            expected_revision=2,
            question="follow up?",
            answer_language="en",
            request_id=str(uuid4()),
        )
        assert "summary_triggered" in outcome.summary_notes
        assert "summary_rejected" in outcome.summary_notes
        assert "summary_published" not in outcome.summary_notes
        async with UnitOfWork(database.sessions) as work:
            latest = await work.summaries.latest(session.id, client_id)
            await work.commit()
        assert latest is not None
        assert latest.id == prior.id
        assert latest.covered_through_sequence == 1
    finally:
        await embeddings.close()


@pytest.mark.asyncio
async def test_cross_session_summary_leakage_is_zero(
    database: Database,
    qdrant: AsyncQdrantClient,
) -> None:
    """Foreign clients cannot read another session's summary content or messages."""
    settings = get_settings()
    service, embeddings = _service(settings, database, qdrant)
    owner = f"owner-{uuid4().hex}"
    foreign = f"foreign-{uuid4().hex}"
    try:
        session, token = await service.create_session(owner)
        await _seed_completed_turns(
            database,
            session_id=session.id,
            client_id=owner,
            questions=["Secret plan details for owner only."],
        )
        async with UnitOfWork(database.sessions) as work:
            messages = await work.messages.list_user_messages(session.id, owner)
            await work.summaries.add_validated(
                session.id,
                owner,
                1,
                SUMMARY_SCHEMA_VERSION,
                {
                    "schema_version": SUMMARY_SCHEMA_VERSION,
                    "covered_through_sequence": 1,
                    "active_topic": "secret",
                    "user_entities": [
                        {
                            "message_id": str(messages[0].id),
                            "quote": "Secret plan",
                            "polarity": "assertion",
                            "text": "Secret plan details",
                        }
                    ],
                    "user_conditions": [],
                    "unresolved_questions": [],
                    "referents": [],
                    "ambiguities": [],
                },
            )
            await work.commit()

        with pytest.raises(ScopeNotFound):
            await service.list_messages(foreign, session.id, token)
        with pytest.raises(ScopeNotFound):
            await service.rebuild_summary(client_id=foreign, token=token, session_id=session.id)
        async with UnitOfWork(database.sessions) as work:
            with pytest.raises(ScopeNotFound):
                await work.summaries.latest(session.id, foreign)
    finally:
        await embeddings.close()


@pytest.mark.asyncio
async def test_second_incremental_summary_advances_and_keeps_post_cover_entity(
    database: Database,
    qdrant: AsyncQdrantClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second incremental summary advances covered and retains a post-cover USER fact."""
    settings = get_settings()
    service, embeddings = _service(settings, database, qdrant, trigger_turns=2)
    monkeypatch.setattr(
        "app.services.conversations.ask",
        AsyncMock(return_value=_stub_ask_result()),
    )
    client_id = f"incr2-{uuid4().hex}"
    try:
        session, token = await service.create_session(client_id)
        await _seed_completed_turns(
            database,
            session_id=session.id,
            client_id=client_id,
            questions=[
                "I am on the Standard plan.",
                "I do not want Enterprise features.",
                "What is the monthly price?",
            ],
        )
        first = await service.ask(
            client_id=client_id,
            token=token,
            session_id=session.id,
            client_turn_id=f"ask1-{uuid4().hex}",
            expected_revision=3,
            question="And seats?",
            answer_language="en",
            request_id=str(uuid4()),
        )
        assert "summary_published" in first.summary_notes
        async with UnitOfWork(database.sessions) as work:
            after_first = await work.summaries.latest(session.id, client_id)
            await work.commit()
        assert after_first is not None
        covered_first = after_first.covered_through_sequence
        # First ask consumed revision 3 → session revision is 4.
        post_ask_revision = 4
        await _seed_completed_turns(
            database,
            session_id=session.id,
            client_id=client_id,
            questions=[
                "Our CRM nickname is HELIX.",
                "We also use Slack.",
                "Remind me about refunds later.",
            ],
            start_revision=post_ask_revision,
        )
        second = await service.ask(
            client_id=client_id,
            token=token,
            session_id=session.id,
            client_turn_id=f"ask2-{uuid4().hex}",
            expected_revision=post_ask_revision + 3,
            question="What nickname did I give?",
            answer_language="en",
            request_id=str(uuid4()),
        )
        assert "summary_published" in second.summary_notes
        async with UnitOfWork(database.sessions) as work:
            latest = await work.summaries.latest(session.id, client_id)
            await work.commit()
        assert latest is not None
        assert latest.covered_through_sequence > covered_first
        content = latest.content if isinstance(latest.content, dict) else {}
        dumped = str(content)
        assert "HELIX" in dumped
    finally:
        await embeddings.close()


@pytest.mark.asyncio
async def test_rebuild_summary_cli_path(
    database: Database,
    qdrant: AsyncQdrantClient,
) -> None:
    """Maintenance rebuild publishes from original user messages only."""
    settings = get_settings()
    service, embeddings = _service(settings, database, qdrant)
    client_id = f"rebuild-{uuid4().hex}"
    try:
        session, token = await service.create_session(client_id)
        await _seed_completed_turns(
            database,
            session_id=session.id,
            client_id=client_id,
            questions=[
                "I am on Pro.",
                "I do not want annual billing.",
            ],
        )
        outcome = await service.rebuild_summary(
            client_id=client_id,
            token=token,
            session_id=session.id,
        )
        assert outcome.summary is not None
        assert outcome.reason is None
        published = outcome.summary
        assert published.version >= 1
        assert published.covered_through_sequence == 2
        again = await service.rebuild_summary(
            client_id=client_id,
            token=token,
            session_id=session.id,
        )
        assert again.summary is not None
        assert again.reason is None
        assert again.summary.version == published.version + 1
        assert again.summary.covered_through_sequence == 2
    finally:
        await embeddings.close()


@pytest.mark.asyncio
async def test_delete_session_cascades_summary(
    database: Database,
    qdrant: AsyncQdrantClient,
) -> None:
    """Deleting a session removes its summary rows."""
    settings = get_settings()
    service, embeddings = _service(settings, database, qdrant)
    client_id = f"cascade-{uuid4().hex}"
    try:
        session, token = await service.create_session(client_id)
        await _seed_completed_turns(
            database,
            session_id=session.id,
            client_id=client_id,
            questions=["Cascade me."],
        )
        await service.rebuild_summary(client_id=client_id, token=token, session_id=session.id)
        assert await service.delete_session(client_id, session.id, token) is True
        async with database.engine.connect() as connection:
            from sqlalchemy import text

            count = await connection.scalar(
                text("SELECT count(*) FROM conversation_summaries WHERE session_id=:id"),
                {"id": session.id},
            )
        assert count == 0
    finally:
        await embeddings.close()
