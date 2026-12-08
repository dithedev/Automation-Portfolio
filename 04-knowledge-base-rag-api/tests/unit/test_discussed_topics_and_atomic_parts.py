"""Free tests for discussed_topics retention, unified pins, and atomic parts."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from app.constants import SUMMARY_SCHEMA_VERSION
from app.conversation.memory import pack_recent_memory
from app.conversation.reanchor import select_reanchored_messages, select_retained_user_pins
from app.conversation.schemas import (
    ConversationSummaryContent,
    ProvenancedSlot,
    SlotPolarity,
    serialize_summary_for_prompt,
)
from app.conversation.validation import (
    sanitize_summary_against_user_messages,
    validate_summary_provenance,
)
from app.domain.enums import AnswerStatus, MessageRole
from app.domain.models import Message
from app.indexing.errors import IndexValidationError
from app.ingestion.tokenization import TiktokenTokenizer
from app.services.answer_schemas import AnswerClaim, StructuredAnswer
from app.services.evidence_schemas import EvidenceAssessment, EvidenceSupport, PartAssessment
from app.texts.conversation import SUMMARY_FOREIGN_MESSAGE, SUMMARY_QUOTE_MISMATCH
from app.understanding.codes import AnalysisStructureCode
from app.understanding.schemas import (
    PartAnswerMode,
    QueryAnalysis,
    QueryPart,
    SearchQuery,
    SourceMode,
)
from app.understanding.validation import validate_analysis_output
from app.validation.hypothesis_coverage import recompute_claim_coverage


def _msg(content: str, *, mid: UUID | None = None, role: MessageRole = MessageRole.USER) -> Message:
    """Build one transcript message."""
    return Message(
        id=mid or uuid4(),
        session_id=uuid4(),
        turn_id=uuid4(),
        role=role,
        content=content,
        created_at=datetime.now(UTC),
    )


def test_discussed_topic_provenance_accepts_user_quote() -> None:
    """USER-backed discussed_topics pass provenance with schema v2."""
    user = _msg("What is the first-purchase window for eligibility?")
    content = ConversationSummaryContent(
        schema_version=SUMMARY_SCHEMA_VERSION,
        covered_through_sequence=1,
        discussed_topics=(
            ProvenancedSlot(
                message_id=user.id,
                quote="first-purchase window",
                polarity=SlotPolarity.ASSERTION,
                scope_key="topic:first_purchase",
                text="first-purchase eligibility",
            ),
        ),
    )
    result = validate_summary_provenance(
        content,
        user_messages=[user],
        previous_covered=0,
        max_completed_sequence=1,
    )
    assert result.ok is True
    rendered = serialize_summary_for_prompt(content)
    assert "topic[assertion]" in rendered
    assert "first-purchase eligibility" in rendered


def test_discussed_topic_rejects_assistant_message_id() -> None:
    """Topic slots must cite USER messages present in the allowlist."""
    assistant = _msg("The window is 14 days.", role=MessageRole.ASSISTANT)
    content = ConversationSummaryContent(
        covered_through_sequence=1,
        discussed_topics=(
            ProvenancedSlot(
                message_id=assistant.id,
                quote="14 days",
                text="refund window",
                scope_key="topic:refund",
            ),
        ),
    )
    result = validate_summary_provenance(
        content,
        user_messages=[],
        previous_covered=0,
        max_completed_sequence=1,
    )
    assert result.ok is False
    assert result.issues[0].code == SUMMARY_FOREIGN_MESSAGE


def test_discussed_topic_rejects_bad_quote() -> None:
    """Topic quotes must be exact substrings of the USER message."""
    user = _msg("Tell me about webhook authentication.")
    content = ConversationSummaryContent(
        covered_through_sequence=1,
        discussed_topics=(
            ProvenancedSlot(
                message_id=user.id,
                quote="not in the message",
                text="webhooks",
                scope_key="topic:webhooks",
            ),
        ),
    )
    result = validate_summary_provenance(
        content,
        user_messages=[user],
        previous_covered=0,
        max_completed_sequence=1,
    )
    assert result.ok is False
    assert any(issue.code == SUMMARY_QUOTE_MISMATCH for issue in result.issues)


def test_topic_slot_reanchors_into_unified_pins() -> None:
    """Covered topic-opening USER messages reappear via select_retained_user_pins."""
    topic_user = _msg("New topic: how does inbound webhook auth work?")
    other = _msg("Our nickname is NORTH.")
    summary = ConversationSummaryContent(
        covered_through_sequence=2,
        user_entities=(
            ProvenancedSlot(
                message_id=other.id,
                quote="NORTH",
                text="nickname NORTH",
                scope_key="nickname",
            ),
        ),
        discussed_topics=(
            ProvenancedSlot(
                message_id=topic_user.id,
                quote="inbound webhook auth",
                text="webhook authentication",
                scope_key="topic:webhook_auth",
            ),
        ),
    )
    by_id = {topic_user.id: topic_user, other.id: other}
    pins = select_retained_user_pins(summary=summary, messages_by_id=by_id)
    pin_ids = {message.id for message in pins}
    assert topic_user.id in pin_ids
    assert other.id in pin_ids
    assert select_reanchored_messages(summary, by_id)
    packed = pack_recent_memory(
        [],
        tokenizer=TiktokenTokenizer(),
        token_budget=3500,
        current_question="Summarize topics we raised and our nickname.",
        summary=summary,
        pinned=pins,
    )
    excerpts = " ".join(label.excerpt for label in packed.history_labels)
    assert "webhook auth" in excerpts or "NORTH" in excerpts
    assert "Validated conversation summary:" in packed.prompt_block
    assert "topic[assertion]" in packed.prompt_block


def test_non_slot_covered_user_not_auto_pinned() -> None:
    """Unified pins do not pin-all: covered USER without a slot stays out."""
    slotted = _msg("Our alias is ORBIT.")
    unslotted = _msg("Just saying hello in passing.")
    summary = ConversationSummaryContent(
        covered_through_sequence=2,
        user_entities=(
            ProvenancedSlot(
                message_id=slotted.id,
                quote="ORBIT",
                text="alias ORBIT",
                scope_key="alias",
            ),
        ),
    )
    pins = select_retained_user_pins(
        summary=summary,
        messages_by_id={slotted.id: slotted, unslotted.id: unslotted},
    )
    assert [message.id for message in pins] == [slotted.id]


def test_mixed_summarize_requires_at_least_two_parts() -> None:
    """Mixed summarize/enumerate with a single part fails structural validation."""
    analysis = QueryAnalysis(
        resolved_question="Summarize nickname and documented monthly price.",
        detected_language="en",
        answer_language="en",
        retrieval_language="en",
        source_mode=SourceMode.MIXED,
        goals=("summarize",),
        parts=(
            QueryPart(
                part_id="bundled",
                text="nickname and monthly price",
                answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                search_queries=(SearchQuery(text="monthly price", language="en"),),
            ),
        ),
        topic_action="continue",
    )
    with pytest.raises(IndexValidationError) as exc:
        validate_analysis_output(analysis, original_question=analysis.resolved_question)
    assert AnalysisStructureCode.SUMMARIZE_PARTS_NOT_ATOMIC.value in str(exc.value)


def test_mixed_summarize_two_parts_ok() -> None:
    """Mixed summarize with separate conversation and lookup parts validates."""
    analysis = QueryAnalysis(
        resolved_question="Summarize nickname and documented monthly price.",
        detected_language="en",
        answer_language="en",
        retrieval_language="en",
        source_mode=SourceMode.MIXED,
        goals=("summarize",),
        parts=(
            QueryPart(
                part_id="nickname",
                text="user nickname from conversation",
                answer_mode=PartAnswerMode.VERIFY_PREMISE,
                search_queries=(SearchQuery(text="nickname conversation", language="en"),),
            ),
            QueryPart(
                part_id="monthly",
                text="documented monthly price",
                answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                search_queries=(SearchQuery(text="monthly price", language="en"),),
            ),
        ),
        topic_action="continue",
    )
    out = validate_analysis_output(analysis, original_question=analysis.resolved_question)
    assert len(out.parts) == 2
    assert {part.answer_mode for part in out.parts} == {
        PartAnswerMode.VERIFY_PREMISE,
        PartAnswerMode.DOCUMENTED_LOOKUP,
    }


def test_sanitize_rebinds_foreign_id_when_quote_unique() -> None:
    """Foreign message_ids are repaired via unique quote match before publish."""
    user = _msg("What is the first-purchase refund window?")
    foreign = uuid4()
    dirty = ConversationSummaryContent(
        covered_through_sequence=1,
        discussed_topics=(
            ProvenancedSlot(
                message_id=foreign,
                quote="first-purchase refund window",
                text="refund topic",
                scope_key="topic:refund",
            ),
        ),
    )
    clean = sanitize_summary_against_user_messages(dirty, [user])
    assert len(clean.discussed_topics) == 1
    assert clean.discussed_topics[0].message_id == user.id
    result = validate_summary_provenance(
        clean,
        user_messages=[user],
        previous_covered=0,
        max_completed_sequence=1,
    )
    assert result.ok is True


def test_sanitize_drops_unmatched_foreign_slot() -> None:
    """Slots with no matching USER quote are dropped rather than inventing ids."""
    user = _msg("Our nickname is ORBIT.")
    dirty = ConversationSummaryContent(
        covered_through_sequence=1,
        user_entities=(
            ProvenancedSlot(
                message_id=uuid4(),
                quote="not present anywhere",
                text="ghost",
            ),
        ),
        discussed_topics=(
            ProvenancedSlot(
                message_id=user.id,
                quote="ORBIT",
                text="nickname",
                scope_key="nickname",
            ),
        ),
    )
    clean = sanitize_summary_against_user_messages(dirty, [user])
    assert clean.user_entities == ()
    assert len(clean.discussed_topics) == 1


def test_sanitize_all_dropped_returns_original_for_validate_reject() -> None:
    """Total provenance loss fails closed: return original so validate rejects."""
    user = _msg("Catalog item Alpha has a documented list amount.")
    dirty = ConversationSummaryContent(
        covered_through_sequence=1,
        user_entities=(
            ProvenancedSlot(
                message_id=uuid4(),
                quote="invented-quote-absent",
                text="assistant said refund approved",
            ),
        ),
    )
    cleaned = sanitize_summary_against_user_messages(dirty, [user])
    assert cleaned is dirty
    result = validate_summary_provenance(
        cleaned,
        user_messages=[user],
        previous_covered=0,
        max_completed_sequence=1,
    )
    assert result.ok is False
    codes = {issue.code for issue in result.issues}
    assert SUMMARY_FOREIGN_MESSAGE in codes


def test_coverage_partial_when_one_part_missing_claims() -> None:
    """Per-part coverage yields partial when only a subset of parts have claims."""
    analysis = QueryAnalysis(
        resolved_question="Summarize a and b.",
        detected_language="en",
        answer_language="en",
        retrieval_language="en",
        source_mode=SourceMode.CONVERSATION,
        goals=("summarize",),
        parts=(
            QueryPart(
                part_id="a",
                text="fact a",
                answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                search_queries=(SearchQuery(text="a", language="en"),),
            ),
            QueryPart(
                part_id="b",
                text="fact b",
                answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                search_queries=(SearchQuery(text="b", language="en"),),
            ),
        ),
        topic_action="continue",
    )
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="a",
                text="User stated fact a.",
                evidence_refs=("H1",),
                evidence_kind="conversation",
            ),
        ),
        unanswered_part_ids=(),
    )
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="a",
                support=EvidenceSupport.RELATED_ONLY,
                need_recovery=False,
                selected_evidence_ids=(),
            ),
            PartAssessment(
                part_id="b",
                support=EvidenceSupport.RELATED_ONLY,
                need_recovery=True,
                selected_evidence_ids=(),
            ),
        ),
        need_recovery=True,
    )
    recomputed = recompute_claim_coverage(analysis, answer, assessment)
    assert recomputed.proposed_status is AnswerStatus.PARTIAL
    assert recomputed.unanswered_part_ids == ("b",)
