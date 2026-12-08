"""General invariants: inert B1 roles, multi-violation collect, lookup ownership."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from app.conversation.schemas import ConversationSummaryContent, ProvenancedSlot, SlotPolarity
from app.conversation.validation import retain_prior_assertion_slots
from app.domain.enums import MessageRole
from app.domain.models import Message
from app.retrieval.multipart import collect_dense_texts, knowledge_lookup_parts
from app.understanding.schemas import (
    ConstraintKind,
    ConstraintMention,
    ConstraintUsageRole,
    PartAnswerMode,
    QueryAnalysis,
    QueryPart,
    SearchQuery,
    SourceMode,
)
from app.understanding.validation import (
    collect_b1_structure_violations,
    is_b1_active,
    normalize_inert_b1_roles,
    validate_analysis_output,
)


def _sq(text: str = "lookup") -> tuple[SearchQuery, ...]:
    """One english search query."""
    return (SearchQuery(text=text, language="en", role="english"),)


def test_inert_fact_to_verify_without_hypothesis_does_not_activate_b1() -> None:
    """Model-assigned fact_to_verify alone must not enable B1 structure gates."""
    analysis = QueryAnalysis(
        resolved_question="What is the unpublished metric value?",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        constraints=(
            ConstraintMention(
                constraint_id="c1",
                kind=ConstraintKind.ASSERTION,
                usage_role=ConstraintUsageRole.FACT_TO_VERIFY,
                text="unpublished metric",
                provenance="user_question",
            ),
        ),
        parts=(
            QueryPart(
                part_id="p1",
                text="unpublished metric value",
                answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                search_queries=_sq("unpublished metric"),
            ),
        ),
    )
    assert is_b1_active(analysis) is False
    normalized = normalize_inert_b1_roles(analysis)
    assert normalized.constraints[0].usage_role is ConstraintUsageRole.OTHER
    validated = validate_analysis_output(
        analysis,
        original_question="What is the unpublished metric value?",
    )
    assert validated.constraints[0].usage_role is ConstraintUsageRole.OTHER
    assert is_b1_active(validated) is False


def test_hypothesis_still_activates_b1_and_collects_all_violations() -> None:
    """User hypothesis keeps B1 active; collector returns every violation code."""
    analysis = QueryAnalysis(
        resolved_question="Assuming rate is 7, what is the documented period total?",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        constraints=(
            ConstraintMention(
                constraint_id="c_premise",
                kind=ConstraintKind.HYPOTHESIS,
                usage_role=ConstraintUsageRole.FACT_TO_VERIFY,
                text="7",
                provenance="user_question",
            ),
        ),
        parts=(
            QueryPart(
                part_id="p_lookup",
                text="period total",
                answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                search_queries=_sq("period total"),
            ),
        ),
    )
    assert is_b1_active(analysis) is True
    codes = collect_b1_structure_violations(analysis)
    assert "analysis_structure_requested_result_missing" in codes
    assert "analysis_structure_fact_to_verify_unscoped" in codes
    assert len(codes) >= 2


def test_knowledge_lookup_parts_exclude_verify_premise() -> None:
    """KB search and dense texts belong only to documented_lookup parts."""
    parts = (
        QueryPart(
            part_id="p_recall",
            text="recall nickname",
            answer_mode=PartAnswerMode.VERIFY_PREMISE,
            search_queries=_sq("recall nickname"),
        ),
        QueryPart(
            part_id="p_price",
            text="documented monthly price",
            answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
            search_queries=_sq("documented monthly price"),
        ),
    )
    owned = knowledge_lookup_parts(parts)
    assert [part.part_id for part in owned] == ["p_price"]
    dense = collect_dense_texts(parts)
    assert dense == ("documented monthly price",)
    assert "recall nickname" not in dense


def test_retain_prior_assertion_slots_unions_missing_keys() -> None:
    """Prior assertion slots are copied when the model omits them."""
    msg_id = uuid4()
    prior = ConversationSummaryContent(
        covered_through_sequence=9,
        user_entities=(
            ProvenancedSlot(
                message_id=msg_id,
                quote="Call it ORBIT",
                polarity=SlotPolarity.ASSERTION,
                scope_key="crm_nickname",
                text="ORBIT",
            ),
        ),
    )
    candidate = ConversationSummaryContent(
        covered_through_sequence=15,
        user_conditions=(
            ProvenancedSlot(
                message_id=msg_id,
                quote="no annual",
                polarity=SlotPolarity.NEGATION,
                scope_key="billing_period",
                text="no annual",
            ),
        ),
    )
    user = Message(
        id=msg_id,
        session_id=uuid4(),
        turn_id=uuid4(),
        role=MessageRole.USER,
        content="Call it ORBIT. Prefer no annual.",
        created_at=datetime.now(UTC),
    )
    merged = retain_prior_assertion_slots(candidate, prior, user_messages=[user])
    assert any(slot.scope_key == "crm_nickname" for slot in merged.user_entities)
    assert any(slot.scope_key == "billing_period" for slot in merged.user_conditions)
