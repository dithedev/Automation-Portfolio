"""B1 conversation candidacy: typed USER-H + VERIFY_PREMISE / CONVERSATION rules."""

from __future__ import annotations

from uuid import uuid4

from app.conversation.memory import HistoryLabel, user_history_allowlist
from app.domain.enums import AnswerStatus, MessageRole
from app.services.answer_schemas import AnswerClaim, StructuredAnswer
from app.services.evidence_schemas import (
    EvidenceAssessment,
    EvidenceSupport,
    PartAssessment,
)
from app.texts.answering import VALIDATION_EVIDENCE_KIND_INVALID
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
from app.validation.claims import check_claim_evidence_kinds
from app.validation.derivation_permission import (
    build_b1_publication_plan,
    strip_claims_outside_allowlist,
)
from app.validation.numbers import check_numbers


def _sq(text: str = "q") -> tuple[SearchQuery, ...]:
    """One English search query."""
    return (SearchQuery(text=text, language="en", role="english"),)


def _mixed_b1() -> QueryAnalysis:
    """MIXED-shaped B1: verify user premise + documented lookup result."""
    return QueryAnalysis(
        resolved_question=(
            "Assuming CatalogAlias is WidgetNine and period_preference is monthly, "
            "what is the documented CatalogItem period total?"
        ),
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.MIXED,
        goals=("explain",),
        constraints=(
            ConstraintMention(
                constraint_id="c_premise",
                kind=ConstraintKind.HYPOTHESIS,
                usage_role=ConstraintUsageRole.FACT_TO_VERIFY,
                text="CatalogAlias is WidgetNine",
                provenance="user_question",
            ),
            ConstraintMention(
                constraint_id="c_result",
                kind=ConstraintKind.ASSERTION,
                usage_role=ConstraintUsageRole.REQUESTED_RESULT,
                text="documented CatalogItem period total",
                provenance="user_question",
            ),
        ),
        parts=(
            QueryPart(
                part_id="p_verify",
                text="Verify CatalogAlias premise",
                answer_mode=PartAnswerMode.VERIFY_PREMISE,
                scoped_constraint_ids=("c_premise",),
                search_queries=_sq("CatalogAlias WidgetNine"),
            ),
            QueryPart(
                part_id="p_result",
                text="Documented CatalogItem period total",
                answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                scoped_constraint_ids=("c_result",),
                search_queries=_sq("CatalogItem period total"),
            ),
        ),
    )


def _unsupported() -> EvidenceAssessment:
    """No S-SUPPORTS for either part."""
    return EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p_verify",
                support=EvidenceSupport.RELATED_ONLY,
                selected_evidence_ids=(),
            ),
            PartAssessment(
                part_id="p_result",
                support=EvidenceSupport.RELATED_ONLY,
                selected_evidence_ids=(),
            ),
        )
    )


def _history_label(
    label: str,
    *,
    role: MessageRole = MessageRole.USER,
    excerpt: str = "CatalogAlias is WidgetNine.",
) -> HistoryLabel:
    """One packed history label for allowlist / validation fixtures."""
    return HistoryLabel(
        label=label,
        message_id=uuid4(),
        turn_id=uuid4(),
        role=role.value,
        sequence=1,
        excerpt=excerpt,
    )


def test_user_history_alone_does_not_open_unsupported_documented_lookup() -> None:
    """Arbitrary USER H must not admit unsupported documented_lookup parts."""
    plan = build_b1_publication_plan(
        _mixed_b1(),
        _unsupported(),
        user_history_available=True,
    )
    assert plan.b1_active is True
    assert plan.normal_publishable_part_ids == frozenset()
    assert "p_verify" in plan.allowed_part_ids
    assert "p_result" not in plan.allowed_part_ids
    # Early abstain cancelled only because verify candidacy exists - not all parts.
    assert plan.allowed_part_ids == frozenset({"p_verify"})


def test_no_user_history_keeps_empty_allowlist_for_early_abstain() -> None:
    """Without USER H, unsupported B1 stays empty (early-abstain eligible)."""
    plan = build_b1_publication_plan(
        _mixed_b1(),
        _unsupported(),
        user_history_available=False,
    )
    assert plan.allowed_part_ids == frozenset()
    assert plan.normal_publishable_part_ids == frozenset()


def test_mixed_parts_only_verify_premise_gets_conversation_candidacy() -> None:
    """USER H admits verify_premise only; sibling documented_lookup stays closed."""
    plan = build_b1_publication_plan(
        _mixed_b1(),
        _unsupported(),
        user_history_available=True,
    )
    knowledge = plan.normal_publishable_part_ids | plan.conflict_publishable_part_ids
    assert knowledge == frozenset()
    assert plan.allowed_part_ids == frozenset({"p_verify"})

    claims = (
        AnswerClaim(
            claim_id="c_conv",
            part_id="p_verify",
            text="CatalogAlias is WidgetNine.",
            evidence_refs=("H1",),
            evidence_kind="conversation",
        ),
        AnswerClaim(
            claim_id="c_know",
            part_id="p_result",
            text="CatalogItem period total is 98.",
            evidence_refs=("S1",),
            evidence_kind="knowledge",
        ),
        AnswerClaim(
            claim_id="c_know_on_verify",
            part_id="p_verify",
            text="CatalogAlias is WidgetNine per docs.",
            evidence_refs=("S1",),
            evidence_kind="knowledge",
        ),
    )
    stripped = strip_claims_outside_allowlist(
        claims,
        plan.allowed_part_ids,
        knowledge_part_ids=knowledge,
    )
    assert {c.claim_id for c in stripped} == {"c_conv"}


def test_conversation_mode_opens_all_parts_when_user_history_present() -> None:
    """Turn-wide CONVERSATION + USER H admits every analysis part for generation."""
    analysis = _mixed_b1().model_copy(update={"source_mode": SourceMode.CONVERSATION})
    plan = build_b1_publication_plan(
        analysis,
        _unsupported(),
        user_history_available=True,
    )
    assert plan.allowed_part_ids == frozenset({"p_verify", "p_result"})
    assert plan.normal_publishable_part_ids == frozenset()


def test_strip_keeps_conversation_drops_knowledge_on_candidate_part() -> None:
    """On a conversation-candidate part, conversation claims keep; knowledge drop."""
    allowed = frozenset({"p_verify"})
    knowledge: frozenset[str] = frozenset()
    claims = (
        AnswerClaim(
            claim_id="ok",
            part_id="p_verify",
            text="CatalogAlias is WidgetNine.",
            evidence_refs=("H1",),
            evidence_kind="conversation",
        ),
        AnswerClaim(
            claim_id="bad",
            part_id="p_verify",
            text="CatalogAlias is WidgetNine.",
            evidence_refs=("S1",),
            evidence_kind="knowledge",
        ),
    )
    stripped = strip_claims_outside_allowlist(claims, allowed, knowledge_part_ids=knowledge)
    assert [c.claim_id for c in stripped] == ["ok"]


def test_irrelevant_user_h_numeric_claim_fails_number_check() -> None:
    """Conversation claim with numeral absent from cited USER H fails deterministically."""
    history = {
        "H1": _history_label("H1", excerpt="CatalogAlias is WidgetNine."),
    }
    answer_claims = (
        AnswerClaim(
            claim_id="c1",
            part_id="p_result",
            text="CatalogItem period total is 98.",
            evidence_refs=("H1",),
            evidence_kind="conversation",
            claim_type="numeric",
        ),
    )
    structured = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=answer_claims,
        unanswered_part_ids=(),
    )
    issues = check_numbers(structured, labels={}, history_labels=history)
    assert issues


def test_assistant_and_unknown_h_rejected() -> None:
    """ASSISTANT H and out-of-pack H fail evidence_kind validation."""
    history = {
        "H1": _history_label("H1", role=MessageRole.ASSISTANT, excerpt="Total is 98."),
    }
    claims = (
        AnswerClaim(
            claim_id="c_asst",
            part_id="p_verify",
            text="Total is 98.",
            evidence_refs=("H1",),
            evidence_kind="conversation",
        ),
        AnswerClaim(
            claim_id="c_missing",
            part_id="p_verify",
            text="CatalogAlias is WidgetNine.",
            evidence_refs=("H9",),
            evidence_kind="conversation",
        ),
    )
    structured = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=claims,
        unanswered_part_ids=(),
    )
    issues = check_claim_evidence_kinds(structured, s_labels={}, history_labels=history)
    assert VALIDATION_EVIDENCE_KIND_INVALID in issues


def test_user_history_allowlist_ignores_assistant() -> None:
    """Candidacy boolean must not treat ASSISTANT labels as USER history."""
    labels = (
        _history_label("H1", role=MessageRole.ASSISTANT),
        _history_label("H2", role=MessageRole.USER, excerpt="period_preference monthly"),
    )
    allow = user_history_allowlist(labels)
    assert allow == frozenset({"H2"})
    assert bool(allow) is True
    assert (
        bool(user_history_allowlist((_history_label("H1", role=MessageRole.ASSISTANT),))) is False
    )


def test_s_supported_result_still_in_knowledge_allowlist() -> None:
    """S-SUPPORTS documented_lookup remains knowledge-publishable with USER H."""
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p_verify",
                support=EvidenceSupport.RELATED_ONLY,
                selected_evidence_ids=(),
            ),
            PartAssessment(
                part_id="p_result",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=("S3",),
            ),
        )
    )
    plan = build_b1_publication_plan(
        _mixed_b1(),
        assessment,
        user_history_available=True,
    )
    assert plan.normal_publishable_part_ids == frozenset({"p_result"})
    assert plan.allowed_part_ids == frozenset({"p_verify", "p_result"})
