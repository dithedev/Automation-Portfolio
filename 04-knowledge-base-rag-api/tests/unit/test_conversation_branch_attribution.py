"""Terminal branch shapes for mixed conversation and knowledge publication.

Product code under test stays generic. These cases pin which safe-status paths
can produce abstained or emptied public answers.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from app.conversation.memory import pack_recent_memory
from app.domain.enums import AnswerStatus, MessageRole
from app.domain.models import Message
from app.ingestion.tokenization import TiktokenTokenizer
from app.services.answer_schemas import AnswerClaim
from app.services.ask_pipeline import _safe_status
from app.services.evidence_schemas import (
    EvidenceAssessment,
    EvidenceSupport,
    PartAssessment,
)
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
from app.validation.derivation_permission import (
    build_b1_publication_plan,
    strip_claims_outside_allowlist,
)


def _sq(text: str = "q") -> tuple[SearchQuery, ...]:
    """One English search query."""
    return (SearchQuery(text=text, language="en", role="english"),)


def _msg(role: MessageRole, text: str) -> Message:
    """Build a transcript message with stable ids."""
    return Message(
        id=uuid4(),
        session_id=uuid4(),
        turn_id=uuid4(),
        role=role,
        content=text,
        created_at=datetime.now(tz=UTC),
    )


def _mixed_publication_analysis() -> QueryAnalysis:
    """Mixed membership ask: documented places + planned headcount."""
    return QueryAnalysis(
        resolved_question=(
            "how many Team member places are documented, and what headcount are we planning?"
        ),
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.MIXED,
        goals=("explain",),
        constraints=(
            ConstraintMention(
                constraint_id="c_headcount",
                kind=ConstraintKind.HYPOTHESIS,
                usage_role=ConstraintUsageRole.FACT_TO_VERIFY,
                text="planned headcount",
                provenance="user_question",
            ),
            ConstraintMention(
                constraint_id="c_places",
                kind=ConstraintKind.ASSERTION,
                usage_role=ConstraintUsageRole.REQUESTED_RESULT,
                text="documented member places",
                provenance="user_question",
            ),
        ),
        parts=(
            QueryPart(
                part_id="planned_headcount",
                text="planned headcount",
                answer_mode=PartAnswerMode.VERIFY_PREMISE,
                scoped_constraint_ids=("c_headcount",),
                search_queries=_sq("planned headcount"),
            ),
            QueryPart(
                part_id="documented_places",
                text="documented member places",
                answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                scoped_constraint_ids=("c_places",),
                search_queries=_sq("member places"),
            ),
        ),
    )


def test_safe_status_yields_emptied_claims() -> None:
    """validation_failed_safe_status can emit an emptied public answer."""
    analysis = _mixed_publication_analysis()
    # Assessment marks KB part supported so PARTIAL is retained with unanswered.
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="planned_headcount",
                support=EvidenceSupport.RELATED_ONLY,
                selected_evidence_ids=(),
            ),
            PartAssessment(
                part_id="documented_places",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=("S1",),
            ),
        )
    )
    safe = _safe_status(analysis, assessment)
    assert safe.proposed_status is AnswerStatus.PARTIAL
    assert safe.claims == ()
    assert "planned_headcount" in safe.unanswered_part_ids


def test_early_abstain_cannot_yield_partial() -> None:
    """Early B1 abstain with empty allowlist yields abstained, not partial."""
    analysis = _mixed_publication_analysis()
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="planned_headcount",
                support=EvidenceSupport.RELATED_ONLY,
                selected_evidence_ids=(),
            ),
            PartAssessment(
                part_id="documented_places",
                support=EvidenceSupport.RELATED_ONLY,
                selected_evidence_ids=(),
            ),
        )
    )
    plan = build_b1_publication_plan(analysis, assessment, user_history_available=False)
    assert plan.b1_active is True
    assert plan.allowed_part_ids == frozenset()
    # Early abstain publishes ABSTAINED (pipeline); safe_status with no SUPPORTS → ABSTAINED.
    safe = _safe_status(analysis, assessment)
    assert safe.proposed_status is AnswerStatus.ABSTAINED
    assert safe.claims == ()


def test_verify_candidacy_opens_with_user_h() -> None:
    """With USER H, VERIFY_PREMISE enters allowlist even without S-support."""
    analysis = QueryAnalysis(
        resolved_question="Remind me nickname and billing preference.",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        constraints=(
            ConstraintMention(
                constraint_id="c_premise",
                kind=ConstraintKind.HYPOTHESIS,
                usage_role=ConstraintUsageRole.FACT_TO_VERIFY,
                text="billing preference",
                provenance="user_question",
            ),
            ConstraintMention(
                constraint_id="c_result",
                kind=ConstraintKind.ASSERTION,
                usage_role=ConstraintUsageRole.REQUESTED_RESULT,
                text="nickname",
                provenance="user_question",
            ),
        ),
        parts=(
            QueryPart(
                part_id="p1",
                text="billing preference",
                answer_mode=PartAnswerMode.VERIFY_PREMISE,
                scoped_constraint_ids=("c_premise",),
                search_queries=_sq("billing preference"),
            ),
            QueryPart(
                part_id="p2",
                text="nickname",
                answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                scoped_constraint_ids=("c_result",),
                search_queries=_sq("nickname"),
            ),
        ),
    )
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.RELATED_ONLY,
                selected_evidence_ids=(),
            ),
            PartAssessment(
                part_id="p2",
                support=EvidenceSupport.RELATED_ONLY,
                selected_evidence_ids=(),
            ),
        )
    )
    denied = build_b1_publication_plan(analysis, assessment, user_history_available=False)
    assert denied.allowed_part_ids == frozenset()
    opened = build_b1_publication_plan(analysis, assessment, user_history_available=True)
    assert opened.allowed_part_ids == frozenset({"p1"})
    assert "p2" not in opened.allowed_part_ids


def test_lookup_conversation_claim_stripped_when_not_candidate() -> None:
    """Conversation claim on a lookup part is stripped under B1 allowlist."""
    claim = AnswerClaim(
        claim_id="c_nick",
        part_id="p2",
        text="Nickname is CatalogAlias.",
        evidence_refs=("H8",),
        claim_type="fact",
        evidence_kind="conversation",
    )
    kept = strip_claims_outside_allowlist(
        (claim,),
        allowed_part_ids=frozenset({"p1"}),
        knowledge_part_ids=frozenset({"p2"}),
    )
    assert kept == ()


def test_post_cover_user_fact_retained_via_pin_promotion() -> None:
    """Post-cover USER facts survive the 12-message clamp via pin promotion."""
    tokenizer = TiktokenTokenizer()
    # 8 USER+ASSISTANT pairs (16 msgs) → window keeps last 12 → drops first pair.
    messages: list[Message] = []
    early_user = "We do not want annual billing."
    messages.append(_msg(MessageRole.USER, early_user))
    messages.append(_msg(MessageRole.ASSISTANT, "Noted billing preference."))
    for i in range(7):
        messages.append(_msg(MessageRole.USER, f"Later user turn {i}."))
        messages.append(_msg(MessageRole.ASSISTANT, f"Later assistant turn {i}."))
    # Explicit summary-reanchor pin still merges with auto-promoted USERs.
    pinned = (_msg(MessageRole.USER, "We will have 8 accepted members."),)
    packed = pack_recent_memory(
        messages,
        tokenizer=tokenizer,
        token_budget=50_000,
        current_question="Remind me our preferences.",
        pinned=pinned,
    )
    excerpts = " ".join(label.excerpt for label in packed.history_labels)
    assert "8 accepted members" in excerpts
    assert early_user in excerpts
    assert "Noted billing preference." not in excerpts
    assert "memory_history_dropped" in packed.notes
