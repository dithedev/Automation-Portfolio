"""Verify API mapping, sanitization, locales, concurrency, and memory packing."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.api.concurrency import AskConcurrencyGate
from app.api.errors import ApiError
from app.api.mapping import compose_answer_text, language_support_level, map_ask_result
from app.api.sanitize import sanitize_markdown
from app.conversation.memory import pack_recent_memory
from app.domain.enums import AnswerStatus, MessageRole
from app.domain.models import Message
from app.ingestion.tokenization import TiktokenTokenizer
from app.services.answer_schemas import CoverageSummary, PublishedAnswer
from app.services.ask_pipeline import AskResult
from app.texts.locales import load_locale, locale_string


def test_language_support_level() -> None:
    """Only English is evaluated in the current release."""
    assert language_support_level("en") == "evaluated"
    assert language_support_level("ru") == "best_effort"


def test_sanitize_strips_script() -> None:
    """Source rendering must not keep executable script tags."""
    cleaned = sanitize_markdown('<p>ok</p><script>alert(1)</script>onerror="x"')
    assert "<script" not in cleaned.lower()
    assert "ok" in cleaned


def test_locales_load() -> None:
    """English and Russian locale bundles expose required UI keys."""
    en = load_locale("en")
    assert "app_title" in en
    assert "submit" in load_locale("ru")
    assert locale_string("ru", "submit")
    assert locale_string("zz", "submit") == en["submit"]


@pytest.mark.asyncio
async def test_concurrency_rejects_overflow() -> None:
    """A zero-size queue rejects asks when the semaphore is saturated."""
    gate = AskConcurrencyGate(max_active=1, queue_size=0, queue_timeout_seconds=0.05)
    async with gate.acquire():
        with pytest.raises(ApiError) as exc:
            async with gate.acquire():
                pass
        assert exc.value.status_code == 429
        assert exc.value.retryable is True


def test_map_ask_result_interaction() -> None:
    """Interaction answers stay ungrounded with an empty claim list."""
    published = PublishedAnswer(
        status=AnswerStatus.INTERACTION,
        grounded=False,
        claims=(),
        unanswered_parts=(),
        clarification_question=None,
        coverage=CoverageSummary(answered_parts=0, total_parts=0),
    )
    mapped = map_ask_result(
        AskResult(answer=published, analysis=None, retrieval=None, assessment=None),
        request_id="req-1",
    )
    assert mapped.status == "interaction"
    assert mapped.grounded is False
    assert mapped.request_id == "req-1"
    assert compose_answer_text(published)


def test_memory_pack_budget_and_labels() -> None:
    """Recent memory issues H-labels and respects the token budget."""
    now = datetime.now(tz=UTC)
    messages = [
        Message(
            id=uuid4(),
            session_id=uuid4(),
            turn_id=uuid4(),
            role=MessageRole.USER,
            content=f"message {index} " + ("word " * 40),
            created_at=now,
        )
        for index in range(8)
    ]
    packed = pack_recent_memory(
        messages,
        tokenizer=TiktokenTokenizer(),
        token_budget=200,
        current_question="follow up?",
    )
    assert packed.history_labels
    assert packed.history_labels[0].label.startswith("H")
    assert packed.is_follow_up is True
    assert packed.token_count <= 200 or packed.truncated is True
