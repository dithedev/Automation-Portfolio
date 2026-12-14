"""Neutral tests for empty-parts FSM and direct memory-referent escalate."""

from __future__ import annotations

from uuid import uuid4

import pytest

from app.conversation.memory import HistoryLabel
from app.domain.enums import AnswerStatus, MessageRole
from app.indexing.errors import IndexValidationError
from app.services.answer_schemas import AnswerClaim
from app.services.direct_grounded import DirectGroundedResult, candidate_is_publishable
from app.services.evidence_schemas import EvidenceLabel, EvidenceSupport, PartAssessment
from app.understanding.codes import AnalysisStructureCode
from app.understanding.schemas import (
    PartAnswerMode,
    QueryAnalysis,
    QueryPart,
    SearchQuery,
    SourceMode,
)
from app.understanding.validation import validate_analysis_output


def _label() -> EvidenceLabel:
    """Minimal S1 label for direct publishability checks."""
    return EvidenceLabel(
        label="S1",
        chunk_id=uuid4(),
        generation_id=uuid4(),
        document_id="neutral-doc",
        document_version="1.0",
        section_anchor="sec",
        start_offset=0,
        end_offset=12,
        content_hash="d" * 64,
        excerpt="Neutral fact 9.",
        url="/v1/sources/neutral-doc",
        support=EvidenceSupport.SUPPORTS,
    )


def _part() -> QueryPart:
    """One documented lookup part."""
    return QueryPart(
        part_id="p1",
        text="neutral fact",
        answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
        search_queries=(SearchQuery(text="neutral fact", language="en"),),
    )


def test_validate_analysis_rejects_empty_parts_for_knowledge() -> None:
    """Non-interaction empty parts are invalid analysis output."""
    analysis = QueryAnalysis(
        resolved_question="What about the prior selection?",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        parts=(),
    )
    with pytest.raises(IndexValidationError) as exc:
        validate_analysis_output(analysis, original_question="What about the prior selection?")
    assert AnalysisStructureCode.EMPTY_PARTS_INVALID.value in str(exc.value)


def test_validate_analysis_allows_interaction_empty_parts() -> None:
    """Interaction may keep empty parts."""
    analysis = QueryAnalysis(
        resolved_question="Thanks",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.INTERACTION,
        goals=(),
        parts=(),
    )
    validated = validate_analysis_output(analysis, original_question="Thanks")
    assert validated.source_mode is SourceMode.INTERACTION


def test_direct_empty_parts_escalate_not_interaction() -> None:
    """Direct knowledge empty parts escalate to FULL once, never publish interaction."""
    label = _label()
    raw = DirectGroundedResult(
        resolved_question="Remind me what we chose.",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        parts=(),
        assessment_parts=(),
        proposed_status=AnswerStatus.INTERACTION,
        claims=(),
        escalate_reason="none",
    )
    decision = candidate_is_publishable(
        raw,
        question="Remind me what we chose.",
        labels=(label,),
        generation_id=label.generation_id,
        reasoning_effort="none",
        is_follow_up=True,
        history_labels=(
            HistoryLabel(
                label="H1",
                message_id=uuid4(),
                turn_id=uuid4(),
                role=MessageRole.USER.value,
                sequence=1,
                excerpt="Choose Cobalt weekly.",
            ),
        ),
    )
    assert decision.publishable is None
    assert decision.reject_reason == "escalate:memory_referent"


def test_direct_interaction_still_publishes() -> None:
    """Typed interaction source_mode still early-exits to interaction."""
    label = _label()
    raw = DirectGroundedResult(
        resolved_question="Hello",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.INTERACTION,
        goals=(),
        parts=(),
        assessment_parts=(),
        proposed_status=AnswerStatus.INTERACTION,
        claims=(),
        escalate_reason="none",
    )
    decision = candidate_is_publishable(
        raw,
        question="Hello",
        labels=(label,),
        generation_id=label.generation_id,
        reasoning_effort="none",
    )
    assert decision.reject_reason is None
    assert decision.publishable is not None
    assert decision.publishable.early_exit is True
    assert decision.publishable.structured.proposed_status is AnswerStatus.INTERACTION


def test_direct_conversation_abstain_escalates_memory_referent() -> None:
    """Conversation-mode KB abstain must fail closed into FULL."""
    label = _label()
    raw = DirectGroundedResult(
        resolved_question="Which tier did the user select?",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.CONVERSATION,
        goals=("explain",),
        parts=(_part(),),
        assessment_parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.RELATED_ONLY,
                selected_evidence_ids=("S1",),
            ),
        ),
        proposed_status=AnswerStatus.ABSTAINED,
        claims=(),
        unanswered_part_ids=("p1",),
        escalate_reason="none",
    )
    decision = candidate_is_publishable(
        raw,
        question="Which tier did the user select?",
        labels=(label,),
        generation_id=label.generation_id,
        reasoning_effort="none",
        is_follow_up=True,
        history_labels=(
            HistoryLabel(
                label="H1",
                message_id=uuid4(),
                turn_id=uuid4(),
                role=MessageRole.USER.value,
                sequence=1,
                excerpt="Choose Cobalt weekly.",
            ),
        ),
    )
    assert decision.publishable is None
    assert decision.reject_reason == "escalate:memory_referent"


def test_direct_mixed_abstain_escalates_memory_referent() -> None:
    """Mixed-mode abstain with history fails closed to FULL."""
    label = _label()
    raw = DirectGroundedResult(
        resolved_question="Back to the selection - which cycle?",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.MIXED,
        goals=("explain",),
        parts=(_part(),),
        assessment_parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.IRRELEVANT,
                selected_evidence_ids=(),
            ),
        ),
        proposed_status=AnswerStatus.ABSTAINED,
        claims=(),
        unanswered_part_ids=("p1",),
        escalate_reason="none",
    )
    decision = candidate_is_publishable(
        raw,
        question="Back to the selection - which cycle?",
        labels=(label,),
        generation_id=label.generation_id,
        reasoning_effort="none",
        is_follow_up=True,
        history_labels=(
            HistoryLabel(
                label="H1",
                message_id=uuid4(),
                turn_id=uuid4(),
                role=MessageRole.USER.value,
                sequence=1,
                excerpt="Switch to Cobalt weekly.",
            ),
        ),
    )
    assert decision.publishable is None
    assert decision.reject_reason == "escalate:memory_referent"


def test_direct_cold_knowledge_abstain_with_pack_escalates() -> None:
    """Cold knowledge abstain must not publish when the retrieval pack is nonempty."""
    label = _label()
    raw = DirectGroundedResult(
        resolved_question="Compare alpha fee and beta fee.",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("compare",),
        parts=(
            _part(),
            QueryPart(
                part_id="p2",
                text="beta fee",
                answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                search_queries=(SearchQuery(text="beta fee", language="en"),),
            ),
        ),
        assessment_parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.RELATED_ONLY,
                selected_evidence_ids=("S1",),
            ),
            PartAssessment(
                part_id="p2",
                support=EvidenceSupport.RELATED_ONLY,
                selected_evidence_ids=("S1",),
            ),
        ),
        proposed_status=AnswerStatus.ABSTAINED,
        claims=(),
        unanswered_part_ids=("p1", "p2"),
        escalate_reason="none",
    )
    decision = candidate_is_publishable(
        raw,
        question="Compare alpha fee and beta fee.",
        labels=(label,),
        generation_id=label.generation_id,
        reasoning_effort="none",
        is_follow_up=False,
        history_labels=(),
    )
    assert decision.publishable is None
    assert decision.reject_reason == "escalate:insufficient_evidence"


def test_direct_knowledge_abstain_with_history_escalates() -> None:
    """Knowledge abstain mid-session escalates so FULL can use USER H."""
    label = _label()
    raw = DirectGroundedResult(
        resolved_question="Which selection is currently in effect?",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        parts=(_part(),),
        assessment_parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.RELATED_ONLY,
                selected_evidence_ids=("S1",),
            ),
        ),
        proposed_status=AnswerStatus.ABSTAINED,
        claims=(),
        unanswered_part_ids=("p1",),
        escalate_reason="none",
    )
    decision = candidate_is_publishable(
        raw,
        question="Which selection is currently in effect?",
        labels=(label,),
        generation_id=label.generation_id,
        reasoning_effort="none",
        is_follow_up=True,
        history_labels=(
            HistoryLabel(
                label="H1",
                message_id=uuid4(),
                turn_id=uuid4(),
                role=MessageRole.USER.value,
                sequence=1,
                excerpt="Switch to Cobalt weekly.",
            ),
        ),
    )
    assert decision.publishable is None
    assert decision.reject_reason == "escalate:memory_referent"


def test_format_user_history_evidence_block_omits_assistant() -> None:
    """Prompt helper lists USER H only."""
    from app.conversation.memory import format_user_history_evidence_block

    block = format_user_history_evidence_block(
        (
            HistoryLabel(
                label="H1",
                message_id=uuid4(),
                turn_id=uuid4(),
                role=MessageRole.USER.value,
                sequence=1,
                excerpt="Choose Cobalt weekly.",
            ),
            HistoryLabel(
                label="H2",
                message_id=uuid4(),
                turn_id=uuid4(),
                role=MessageRole.ASSISTANT.value,
                sequence=2,
                excerpt="Cobalt weekly costs 9.",
            ),
        )
    )
    assert "H1|" in block
    assert "Choose Cobalt weekly." in block
    assert "H2|" not in block
    assert "Cobalt weekly costs 9." not in block


def test_invent_from_absence_not_publishable() -> None:
    """Absence invent under false SUPPORTS is rewritten to attested abstain publish."""
    label = _label()
    label = label.model_copy(
        update={"excerpt": "Widget period total is 120 units for the yearly option."}
    )
    raw = DirectGroundedResult(
        resolved_question="What is the Widget monthly amount?",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        parts=(_part(),),
        assessment_parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=("S1",),
            ),
        ),
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="The Widget monthly amount is unpublished in this edition.",
                evidence_refs=("S1",),
                claim_type="absence",
            ),
        ),
        unanswered_part_ids=(),
        escalate_reason="none",
    )
    decision = candidate_is_publishable(
        raw,
        question="What is the Widget monthly amount?",
        labels=(label,),
        generation_id=label.generation_id,
        reasoning_effort="none",
    )
    assert decision.publishable is not None
    assert decision.publishable.structured.proposed_status is AnswerStatus.ABSTAINED
    assessment = decision.publishable.assessment
    assert assessment is not None
    assert assessment.parts[0].support is EvidenceSupport.ABSENCE_ATTESTED
