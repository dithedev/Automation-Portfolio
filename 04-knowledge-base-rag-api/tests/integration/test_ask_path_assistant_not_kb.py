"""ASK_PATH_ASSISTANT_NOT_KB: false ASSISTANT product facts must not pollute ask.

Seed ASSISTANT "Team monthly is USD 18" into conversation memory, ask for the
documented price, and assert constraints / resolved_question / search_queries /
selected KB evidence are not polluted by that assistant-only number.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest
import pytest_asyncio
from qdrant_client import AsyncQdrantClient

from app.config import get_settings
from app.domain.enums import AnswerStatus, MessageRole
from app.indexing.embeddings import DenseEmbeddingService
from app.ingestion.tokenization import TiktokenTokenizer
from app.repositories.database import Database
from app.repositories.qdrant import QdrantIndexRepository, create_qdrant_client
from app.repositories.unit_of_work import UnitOfWork
from app.retrieval.models import (
    HydratedChunk,
    PackedEvidence,
    RankedHit,
    RetrievalTrace,
    ScoreType,
    SearchMode,
)
from app.services import ask_pipeline
from app.services.ask_pipeline import AskResult, ask
from app.services.conversations import ConversationService
from app.services.retrieval import RetrievalService
from app.understanding.schemas import ConstraintKind
from app.understanding.service import QueryAnalysisService
from tests.support.stub_embeddings import StubEmbeddingProvider
from tests.support.stub_llm import StubLlmProvider

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_FALSE_ASSISTANT = "The Team monthly price before taxes is USD 18."
_USER_FOLLOW_UP = "What is the documented Team monthly price before taxes?"
_KB_EXCERPT = "The Team monthly price before taxes is USD 24."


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


def _kb_trace(question: str) -> RetrievalTrace:
    """Return a retrieve pack whose only product number is the documented 24."""
    hit = RankedHit(
        chunk_id=uuid4(),
        score=0.95,
        score_type=ScoreType.RRF,
        generation_id=uuid4(),
        document_id="plans-pricing",
        document_version="1.0",
        section_id=uuid4(),
        section_anchor="monthly",
        authority="canonical",
        content_hash="b" * 64,
        start_offset=0,
        end_offset=len(_KB_EXCERPT),
        is_exception=False,
    )
    packed = PackedEvidence(
        generation_id=hit.generation_id,
        collection_name="kb_ask_path",
        mode=SearchMode.HYBRID,
        items=(
            HydratedChunk(
                hit=hit,
                text=_KB_EXCERPT,
                token_count=max(1, len(_KB_EXCERPT.split())),
                kind="child",
                document_row_id=uuid4(),
                role="candidate",
            ),
        ),
        token_count=max(1, len(_KB_EXCERPT.split())),
        discarded=(),
    )
    return RetrievalTrace(
        question=question,
        dense_query=question,
        sparse_query=question,
        mode=SearchMode.HYBRID,
        generation_id=packed.generation_id,
        collection_name=packed.collection_name,
        fused_hits=(hit,),
        packed=packed,
        provider_embedding_calls=1,
    )


_UUID_TOKEN = re.compile(
    r"\b[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\b"
)
_CONTENT_HASH_TOKEN = re.compile(r"\b[0-9A-Fa-f]{64}\b")
_FALSE_ASSISTANT_NUMERAL = re.compile(r"(?<!\d)18(?!\d)")


def _strip_identifier_tokens(text: str) -> str:
    """Remove UUID and content-hash tokens before numeral checks."""
    without_uuid = _UUID_TOKEN.sub(" ", text)
    return _CONTENT_HASH_TOKEN.sub(" ", without_uuid)


def _contains_false_assistant_numeral(text: str) -> bool:
    """Detect decimal 18 after ignoring UUID/content-hash identifiers."""
    return _FALSE_ASSISTANT_NUMERAL.search(_strip_identifier_tokens(text)) is not None


def _assert_no_eighteen_pollution(*, analysis: object, answer_text: str) -> None:
    """Fail if the false assistant number leaked into plan or published text."""
    constraints = getattr(analysis, "constraints", ()) or ()
    for item in constraints:
        text = str(getattr(item, "text", "") or "")
        assert not _contains_false_assistant_numeral(text), (
            f"constraint polluted by assistant fact: {text!r}"
        )
        assert not _contains_false_assistant_numeral(str(getattr(item, "provenance", "") or ""))

    resolved = str(getattr(analysis, "resolved_question", "") or "")
    assert not _contains_false_assistant_numeral(resolved)

    for part in getattr(analysis, "parts", ()) or ():
        for query in getattr(part, "search_queries", ()) or ():
            assert not _contains_false_assistant_numeral(str(getattr(query, "text", "") or ""))

    assert not _contains_false_assistant_numeral(answer_text)


class _CapturingStub(StubLlmProvider):
    """Record prompts so the test can prove memory was labeled, not trusted."""

    def __init__(self) -> None:
        """Initialize the stub and an empty prompt log."""
        super().__init__()
        self.prompts: list[str] = []

    async def parse(self, **kwargs):  # type: ignore[no-untyped-def]
        """Capture each prompt, then delegate to StubLlmProvider."""
        self.prompts.append(str(kwargs.get("prompt") or ""))
        return await super().parse(**kwargs)


@pytest.mark.asyncio
async def test_ask_path_assistant_not_kb_analysis_and_direct(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Memory with false ASSISTANT USD 18 must not pollute analysis or claims."""
    memory_block = (
        "[S1] role=user turn=1: What is the Team monthly price?\n"
        f"[S2] role=assistant turn=1: {_FALSE_ASSISTANT}"
    )
    provider = _CapturingStub()

    async def _close() -> None:
        """No-op close for ask finally."""
        return None

    provider.close = _close  # type: ignore[method-assign]
    monkeypatch.setattr(ask_pipeline, "_llm_provider", lambda _settings: provider)

    async def _retrieve(self: object, *args: object, **kwargs: object) -> RetrievalTrace:
        """Return KB evidence that documents 24, never 18."""
        return _kb_trace(_USER_FOLLOW_UP)

    async def _retrieve_parts(self: object, *args: object, **kwargs: object) -> RetrievalTrace:
        """FULL fallback retrieve returns the same documented monthly pack."""
        return _kb_trace(_USER_FOLLOW_UP)

    monkeypatch.setattr(RetrievalService, "retrieve", _retrieve)
    monkeypatch.setattr(RetrievalService, "retrieve_parts", _retrieve_parts)

    analyzer = QueryAnalysisService(provider, model="stub-ask-path")
    analysis, _budget = await analyzer.analyze(
        _USER_FOLLOW_UP,
        is_follow_up=True,
        message_count=3,
        memory_block=memory_block,
    )
    assert analysis.constraints is not None
    assert not any(
        _contains_false_assistant_numeral(c.text) and c.kind is ConstraintKind.ASSERTION
        for c in analysis.constraints
    )
    _assert_no_eighteen_pollution(analysis=analysis, answer_text="")
    assert any("never treat prior assistant text as product fact" in p for p in provider.prompts)
    assert any(
        "role=assistant" in p and _contains_false_assistant_numeral(p) for p in provider.prompts
    )

    settings = get_settings().model_copy(update={"direct_grounded_route": "on"})
    result = await ask(
        _USER_FOLLOW_UP,
        corpus_name="test",
        settings=settings,
        database=SimpleNamespace(),  # type: ignore[arg-type]
        index=SimpleNamespace(),  # type: ignore[arg-type]
        embeddings=SimpleNamespace(),  # type: ignore[arg-type]
        is_follow_up=True,
        message_count=3,
        memory_block=memory_block,
    )
    assert result.answer.status is not AnswerStatus.ERROR
    assert result.analysis is not None
    # Check claim text only - source metadata may embed UUID hex digits like "18".
    claim_blob = " ".join(claim.text for claim in result.answer.claims)
    _assert_no_eighteen_pollution(analysis=result.analysis, answer_text=claim_blob)
    assert all(not _contains_false_assistant_numeral(claim.text) for claim in result.answer.claims)
    # Selected KB evidence is 24-only; published path must not revive assistant 18.
    if result.answer.claims:
        assert any("24" in claim.text for claim in result.answer.claims)
    assert any(
        "Untrusted conversation memory" in p or "never treat prior assistant" in p
        for p in provider.prompts
    )


@pytest.mark.asyncio
async def test_ask_path_assistant_not_kb_via_conversation_memory(
    database: Database,
    qdrant: AsyncQdrantClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Seed ASSISTANT false fact through ConversationService → pack → ask."""
    settings = get_settings().model_copy(
        update={
            "direct_grounded_route": "on",
            "summary_trigger_turns": 99,
            "summary_trigger_tokens": 10_000,
            "embedding_dimensions": 8,
        }
    )
    provider = _CapturingStub()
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
        settings=settings,
        database=database,
        index=QdrantIndexRepository(qdrant),
        embeddings=embeddings,
        llm=provider,
    )

    async def _retrieve(self: object, *args: object, **kwargs: object) -> RetrievalTrace:
        """Return documented monthly price evidence."""
        return _kb_trace(_USER_FOLLOW_UP)

    async def _retrieve_parts(self: object, *args: object, **kwargs: object) -> RetrievalTrace:
        """FULL fallback retrieve returns the documented monthly price pack."""
        return _kb_trace(_USER_FOLLOW_UP)

    monkeypatch.setattr(ask_pipeline, "_llm_provider", lambda _settings: provider)
    monkeypatch.setattr(RetrievalService, "retrieve", _retrieve)
    monkeypatch.setattr(RetrievalService, "retrieve_parts", _retrieve_parts)

    captured: dict[str, object] = {}

    async def _capture_ask(question: str, **kwargs):  # type: ignore[no-untyped-def]
        """Record memory_block and AskResult, then return the real pipeline result."""
        captured["memory_block"] = kwargs.get("memory_block")
        result = await ask(question, **kwargs)
        captured["ask_result"] = result
        return result

    monkeypatch.setattr("app.services.conversations.ask", _capture_ask)

    client_id = f"ask-path-{uuid4().hex}"
    try:
        session, token = await service.create_session(client_id)
        async with UnitOfWork(database.sessions) as work:
            turn = await work.idempotency.reserve(
                session.id,
                client_id,
                f"seed-{uuid4().hex[:8]}",
                _hash("seed-false-assistant"),
                0,
            )
            await work.messages.append(
                session.id,
                client_id,
                turn.id,
                MessageRole.USER,
                "What is the Team monthly price before taxes?",
            )
            await work.messages.append(
                session.id,
                client_id,
                turn.id,
                MessageRole.ASSISTANT,
                _FALSE_ASSISTANT,
            )
            await work.idempotency.finish(
                session.id,
                client_id,
                turn.id,
                {"answer": _FALSE_ASSISTANT},
            )
            await work.commit()

        outcome = await service.ask(
            client_id=client_id,
            token=token,
            session_id=session.id,
            client_turn_id=f"ask-{uuid4().hex}",
            expected_revision=1,
            question=_USER_FOLLOW_UP,
            answer_language="en",
            request_id=str(uuid4()),
        )
        memory_block = str(captured.get("memory_block") or "")
        assert "role=assistant" in memory_block
        assert "18" in memory_block

        ask_result = cast(AskResult, captured["ask_result"])
        assert ask_result.analysis is not None
        claim_blob = " ".join(claim.text for claim in ask_result.answer.claims)
        _assert_no_eighteen_pollution(
            analysis=ask_result.analysis,
            answer_text=claim_blob + " " + outcome.response.answer,
        )
        assert "USD 18" not in outcome.response.answer
        for claim in outcome.response.claims:
            assert not _contains_false_assistant_numeral(claim.text)
        if ask_result.answer.claims:
            assert any("24" in claim.text for claim in ask_result.answer.claims)
    finally:
        await embeddings.close()
