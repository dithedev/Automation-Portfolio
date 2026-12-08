"""Stable rebuild-summary failure reasons (no provider calls)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.constants import (
    REBUILD_EMPTY_HISTORY,
    REBUILD_INDEX_VALIDATION_FAILED,
    REBUILD_PROVENANCE_REJECTED,
    REBUILD_STORAGE_CONFLICT,
    REBUILD_UNEXPECTED_ERROR,
)
from app.conversation.validation import ProvenanceIssue, ProvenanceResult
from app.domain.errors import StorageConflict
from app.indexing.errors import IndexValidationError
from app.services.conversations import ConversationService, RebuildSummaryOutcome


@dataclass
class _FakeSettings:
    """Minimal settings surface for ConversationService construction."""

    active_openai_model: str = "test-model"
    summary_max_output_tokens: int = 256
    openai_timeout_seconds: float = 1.0
    openai_api_key: Any = None


class _FakeUnitOfWork:
    """Async context manager that yields a prebuilt fake work object."""

    def __init__(self, work: Any) -> None:
        """Retain the fake UnitOfWork body."""
        self._work = work

    async def __aenter__(self) -> Any:
        """Enter and return the fake work."""
        return self._work

    async def __aexit__(self, *args: object) -> None:
        """Exit without suppressing exceptions."""
        return None


class _AlternatingUnitOfWork:
    """Yield load work first, then publish work on subsequent enters."""

    def __init__(self, load_work: Any, publish_work: Any) -> None:
        """Retain both fake work objects."""
        self._load = load_work
        self._publish = publish_work
        self._n = 0

    async def __aenter__(self) -> Any:
        """Return load work, then publish work."""
        self._n += 1
        return self._load if self._n == 1 else self._publish

    async def __aexit__(self, *args: object) -> None:
        """Exit without suppressing exceptions."""
        return None


def _service() -> ConversationService:
    """Build a ConversationService with mocked adapters."""
    service = ConversationService(
        settings=_FakeSettings(),  # type: ignore[arg-type]
        database=MagicMock(),
        index=MagicMock(),
        embeddings=MagicMock(),
        llm=MagicMock(),
    )
    service.authenticate = AsyncMock(return_value=MagicMock())  # type: ignore[method-assign]
    return service


def _user_message() -> MagicMock:
    """One completed USER message stub."""
    msg = MagicMock()
    msg.id = uuid4()
    msg.content = "I am on Pro."
    msg.sequence = 1
    return msg


@pytest.mark.asyncio
async def test_rebuild_empty_history_reason() -> None:
    """No completed user messages → empty_history."""
    service = _service()
    fake_work = MagicMock()
    fake_work.messages.max_completed_sequence = AsyncMock(return_value=0)
    fake_work.messages.list_user_messages = AsyncMock(return_value=[])
    fake_work.commit = AsyncMock()
    with patch(
        "app.services.conversations.UnitOfWork",
        return_value=_FakeUnitOfWork(fake_work),
    ):
        outcome = await service.rebuild_summary(client_id="c", token="t", session_id=uuid4())
    assert outcome == RebuildSummaryOutcome(summary=None, reason=REBUILD_EMPTY_HISTORY)


@pytest.mark.asyncio
async def test_rebuild_provenance_rejected_reason() -> None:
    """Provenance reject → provenance_rejected."""
    service = _service()
    fake_work = MagicMock()
    fake_work.messages.max_completed_sequence = AsyncMock(return_value=1)
    fake_work.messages.list_user_messages = AsyncMock(return_value=[_user_message()])
    fake_work.commit = AsyncMock()
    summarizer = MagicMock()
    summarizer.summarize = AsyncMock(return_value=MagicMock())
    with (
        patch(
            "app.services.conversations.UnitOfWork",
            return_value=_FakeUnitOfWork(fake_work),
        ),
        patch("app.services.conversations.ConversationSummarizer", return_value=summarizer),
        patch(
            "app.services.conversations.validate_summary_provenance",
            return_value=ProvenanceResult(
                ok=False, issues=(ProvenanceIssue(code="quote_mismatch"),)
            ),
        ),
    ):
        outcome = await service.rebuild_summary(client_id="c", token="t", session_id=uuid4())
    assert outcome.summary is None
    assert outcome.reason == REBUILD_PROVENANCE_REJECTED


@pytest.mark.asyncio
async def test_rebuild_index_validation_failed_reason() -> None:
    """IndexValidationError → index_validation_failed."""
    service = _service()
    fake_work = MagicMock()
    fake_work.messages.max_completed_sequence = AsyncMock(return_value=1)
    fake_work.messages.list_user_messages = AsyncMock(return_value=[_user_message()])
    fake_work.commit = AsyncMock()
    summarizer = MagicMock()
    summarizer.summarize = AsyncMock(side_effect=IndexValidationError("bad schema"))
    with (
        patch(
            "app.services.conversations.UnitOfWork",
            return_value=_FakeUnitOfWork(fake_work),
        ),
        patch("app.services.conversations.ConversationSummarizer", return_value=summarizer),
    ):
        outcome = await service.rebuild_summary(client_id="c", token="t", session_id=uuid4())
    assert outcome.reason == REBUILD_INDEX_VALIDATION_FAILED


@pytest.mark.asyncio
async def test_rebuild_storage_conflict_reason() -> None:
    """StorageConflict on publish → storage_conflict."""
    service = _service()
    candidate = MagicMock()
    candidate.covered_through_sequence = 1
    candidate.model_dump = MagicMock(return_value={})
    load_work = MagicMock()
    load_work.messages.max_completed_sequence = AsyncMock(return_value=1)
    load_work.messages.list_user_messages = AsyncMock(return_value=[_user_message()])
    load_work.commit = AsyncMock()
    publish_work = MagicMock()
    publish_work.summaries.rebuild_validated = AsyncMock(side_effect=StorageConflict("conflict"))
    publish_work.commit = AsyncMock()
    summarizer = MagicMock()
    summarizer.summarize = AsyncMock(return_value=candidate)
    with (
        patch(
            "app.services.conversations.UnitOfWork",
            return_value=_AlternatingUnitOfWork(load_work, publish_work),
        ),
        patch("app.services.conversations.ConversationSummarizer", return_value=summarizer),
        patch(
            "app.services.conversations.validate_summary_provenance",
            return_value=ProvenanceResult(ok=True, issues=()),
        ),
    ):
        outcome = await service.rebuild_summary(client_id="c", token="t", session_id=uuid4())
    assert outcome.reason == REBUILD_STORAGE_CONFLICT


@pytest.mark.asyncio
async def test_rebuild_unexpected_error_reason() -> None:
    """Unhandled exception → unexpected_error."""
    service = _service()
    fake_work = MagicMock()
    fake_work.messages.max_completed_sequence = AsyncMock(return_value=1)
    fake_work.messages.list_user_messages = AsyncMock(return_value=[_user_message()])
    fake_work.commit = AsyncMock()
    summarizer = MagicMock()
    summarizer.summarize = AsyncMock(side_effect=RuntimeError("boom"))
    with (
        patch(
            "app.services.conversations.UnitOfWork",
            return_value=_FakeUnitOfWork(fake_work),
        ),
        patch("app.services.conversations.ConversationSummarizer", return_value=summarizer),
    ):
        outcome = await service.rebuild_summary(client_id="c", token="t", session_id=uuid4())
    assert outcome.reason == REBUILD_UNEXPECTED_ERROR


@pytest.mark.asyncio
async def test_rebuild_success_reason_none() -> None:
    """Successful publish → summary set, reason None."""
    service = _service()
    candidate = MagicMock()
    candidate.covered_through_sequence = 1
    candidate.model_dump = MagicMock(return_value={})
    published = MagicMock()
    published.version = 1
    load_work = MagicMock()
    load_work.messages.max_completed_sequence = AsyncMock(return_value=1)
    load_work.messages.list_user_messages = AsyncMock(return_value=[_user_message()])
    load_work.commit = AsyncMock()
    publish_work = MagicMock()
    publish_work.summaries.rebuild_validated = AsyncMock(return_value=published)
    publish_work.commit = AsyncMock()
    summarizer = MagicMock()
    summarizer.summarize = AsyncMock(return_value=candidate)
    with (
        patch(
            "app.services.conversations.UnitOfWork",
            return_value=_AlternatingUnitOfWork(load_work, publish_work),
        ),
        patch("app.services.conversations.ConversationSummarizer", return_value=summarizer),
        patch(
            "app.services.conversations.validate_summary_provenance",
            return_value=ProvenanceResult(ok=True, issues=()),
        ),
    ):
        outcome = await service.rebuild_summary(client_id="c", token="t", session_id=uuid4())
    assert outcome.summary is published
    assert outcome.reason is None
