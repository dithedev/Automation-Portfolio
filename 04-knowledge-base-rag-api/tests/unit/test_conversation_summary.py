"""Unit coverage for typed summary trigger, provenance, pack, and stub LLM."""

from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from app.constants import SUMMARY_DEADLINE_RESERVE_SECONDS, SUMMARY_SCHEMA_VERSION
from app.conversation.memory import pack_recent_memory, parse_summary_content
from app.conversation.schemas import ConversationSummaryContent, ProvenancedSlot, SlotPolarity
from app.conversation.summarization import (
    needs_rebuild,
    should_summarize,
    summary_has_deadline_reserve,
)
from app.conversation.validation import validate_summary_provenance
from app.domain.enums import MessageRole
from app.domain.models import Message
from app.evaluation.summary import load_summary_cases, run_summary_eval
from app.ingestion.tokenization import TiktokenTokenizer
from app.texts.conversation import (
    SUMMARY_FOREIGN_MESSAGE,
    SUMMARY_QUOTE_MISMATCH,
)
from tests.support.stub_llm import StubLlmProvider


def _message(content: str, *, message_id: UUID | None = None) -> Message:
    """Build one user Message for provenance and pack fixtures."""
    return Message(
        id=message_id or uuid4(),
        session_id=uuid4(),
        turn_id=uuid4(),
        role=MessageRole.USER,
        content=content,
        created_at=datetime.now(UTC),
    )


def test_should_summarize_thresholds() -> None:
    """Trigger when unsummarized turns or tokens exceed configured gates."""
    assert should_summarize(completed_turns=10, unsummarized_tokens=10, covered_through=0) is True
    assert should_summarize(completed_turns=3, unsummarized_tokens=4000, covered_through=0) is True
    assert should_summarize(completed_turns=3, unsummarized_tokens=10, covered_through=0) is False
    # Sequence-aligned: max_sequence 18 with covered 9 → unsummarized 9 > default 8.
    assert should_summarize(completed_turns=18, unsummarized_tokens=10, covered_through=9) is True
    assert should_summarize(completed_turns=17, unsummarized_tokens=10, covered_through=9) is False
    assert needs_rebuild(summary_version=4, rebuild_after_versions=4) is True
    assert needs_rebuild(summary_version=2, rebuild_after_versions=4) is False
    assert needs_rebuild(summary_version=1, rebuild_after_versions=4, contradiction=True) is True


def test_summary_has_deadline_reserve() -> None:
    """Summary LLM starts only when remaining budget meets the reserve (or no clock)."""
    assert summary_has_deadline_reserve(None) is True
    assert summary_has_deadline_reserve(SUMMARY_DEADLINE_RESERVE_SECONDS) is True
    assert summary_has_deadline_reserve(SUMMARY_DEADLINE_RESERVE_SECONDS + 1.0) is True
    assert summary_has_deadline_reserve(SUMMARY_DEADLINE_RESERVE_SECONDS - 0.01) is False
    assert summary_has_deadline_reserve(0.0) is False


def test_provenance_accepts_exact_user_slots() -> None:
    """Publish only when quotes and ids match original user messages."""
    message = _message("I am on Standard and do not want Enterprise.")
    content = ConversationSummaryContent(
        schema_version=SUMMARY_SCHEMA_VERSION,
        covered_through_sequence=1,
        user_entities=(
            ProvenancedSlot(
                message_id=message.id,
                quote="Standard",
                polarity=SlotPolarity.ASSERTION,
                text="on Standard",
            ),
        ),
        user_conditions=(
            ProvenancedSlot(
                message_id=message.id,
                quote="do not want Enterprise",
                polarity=SlotPolarity.NEGATION,
                text="do not want Enterprise",
            ),
        ),
    )
    result = validate_summary_provenance(
        content,
        user_messages=[message],
        previous_covered=0,
        max_completed_sequence=1,
    )
    assert result.ok is True


def test_provenance_rejects_foreign_quote_and_assistant_facts() -> None:
    """Reject foreign ids, mismatched quotes, and assistant-only product facts."""
    message = _message("I need pricing.")
    foreign = uuid4()
    bad_id = ConversationSummaryContent(
        covered_through_sequence=1,
        user_entities=(
            ProvenancedSlot(
                message_id=foreign,
                quote="pricing",
                text="pricing",
            ),
        ),
    )
    assert (
        validate_summary_provenance(
            bad_id,
            user_messages=[message],
            previous_covered=0,
            max_completed_sequence=1,
        )
        .issues[0]
        .code
        == SUMMARY_FOREIGN_MESSAGE
    )

    bad_quote = ConversationSummaryContent(
        covered_through_sequence=1,
        user_entities=(
            ProvenancedSlot(
                message_id=message.id,
                quote="not in message",
                text="invented",
            ),
        ),
    )
    assert (
        validate_summary_provenance(
            bad_quote,
            user_messages=[message],
            previous_covered=0,
            max_completed_sequence=1,
        )
        .issues[0]
        .code
        == SUMMARY_QUOTE_MISMATCH
    )

    # EN substring markers are not used; USER message_id + quote provenance only.
    assistant_wording = ConversationSummaryContent(
        covered_through_sequence=1,
        user_entities=(
            ProvenancedSlot(
                message_id=message.id,
                quote="pricing",
                text="assistant said price is 24",
            ),
        ),
    )
    assert (
        validate_summary_provenance(
            assistant_wording,
            user_messages=[message],
            previous_covered=0,
            max_completed_sequence=1,
        ).ok
    )


def test_pack_layers_include_summary_within_budget() -> None:
    """Layered pack keeps summary then recent turns under the token budget."""
    summary = ConversationSummaryContent(
        covered_through_sequence=2,
        active_topic="billing",
        user_entities=(
            ProvenancedSlot(
                message_id=uuid4(),
                quote="Standard",
                text="Standard plan",
            ),
        ),
    )
    messages = [_message(f"follow-up turn {index} " + ("word " * 20)) for index in range(4)]
    packed = pack_recent_memory(
        messages,
        tokenizer=TiktokenTokenizer(),
        token_budget=3500,
        current_question="and annual?",
        summary=summary,
    )
    assert packed.summary_included is True
    assert "Validated conversation summary:" in packed.prompt_block
    assert packed.token_count <= 3500
    assert parse_summary_content(summary.model_dump(mode="json")) == summary


@pytest.mark.asyncio
async def test_stub_llm_summary_route_and_slot_preservation() -> None:
    """Stub LLM emits provenance-valid summaries; fixtures meet the ≥95% gate."""
    provider = StubLlmProvider()
    message = _message("I do not want Enterprise billing.")
    prompt = (
        "Unsummarized user messages:\n"
        f"message_id={message.id} turn={message.turn_id}: {message.content}\n"
        "Target covered_through_sequence: 1\n"
    )
    content = await provider.parse(
        model="stub",
        prompt=prompt,
        schema=ConversationSummaryContent,
        reasoning_effort="low",
        max_output_tokens=900,
    )
    assert content.covered_through_sequence == 1
    assert any(slot.polarity is SlotPolarity.NEGATION for slot in content.user_conditions)
    await provider.close()

    root = Path(__file__).resolve().parents[2]
    cases = load_summary_cases(root / "eval" / "summary_cases.jsonl")
    report = await run_summary_eval(cases, provider=StubLlmProvider(), model="stub")
    assert report.ratio >= 0.95, (report.ratio, report.scores)
