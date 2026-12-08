"""Conversation-claim publication when KB assessment has no SUPPORTS.

These tests do not change product publication rules. They pin which branches
strip validated USER conversation facts under an empty B1 allowlist.
"""

from __future__ import annotations

from app.domain.enums import AnswerStatus
from app.services.answer_schemas import AnswerClaim
from app.services.ask_pipeline import QualityTrace, _safe_status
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


def _b1_conversation_recall() -> QueryAnalysis:
    """Two-part recall: verify_premise plus documented_lookup under B1."""
    return QueryAnalysis(
        resolved_question="Remind me our CRM nickname and that we refuse annual billing.",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        constraints=(
            ConstraintMention(
                constraint_id="c_premise",
                kind=ConstraintKind.HYPOTHESIS,
                usage_role=ConstraintUsageRole.FACT_TO_VERIFY,
                text="refuse annual billing",
                provenance="user_question",
            ),
            ConstraintMention(
                constraint_id="c_result",
                kind=ConstraintKind.ASSERTION,
                usage_role=ConstraintUsageRole.REQUESTED_RESULT,
                text="CRM nickname",
                provenance="user_question",
            ),
        ),
        parts=(
            QueryPart(
                part_id="p1",
                text="CRM nickname recall",
                answer_mode=PartAnswerMode.VERIFY_PREMISE,
                scoped_constraint_ids=("c_premise",),
                search_queries=_sq("refuse annual billing"),
            ),
            QueryPart(
                part_id="p2",
                text="CRM nickname",
                answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                scoped_constraint_ids=("c_result",),
                search_queries=_sq("CRM nickname"),
            ),
        ),
    )


def _unsupported_assessment() -> EvidenceAssessment:
    """KB assessment with no publishable S-evidence for either part."""
    return EvidenceAssessment(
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


def test_b1_plan_empty_allowlist_triggers_early_abstain_condition() -> None:
    """B1 + no S-support + no USER-H candidacy → empty allowlist (early abstain)."""
    analysis = _b1_conversation_recall()
    assessment = _unsupported_assessment()
    plan = build_b1_publication_plan(analysis, assessment, user_history_available=False)
    assert plan.b1_active is True
    assert plan.normal_publishable_part_ids == frozenset()
    assert plan.allowed_part_ids == frozenset()
    assert plan.b1_active and not plan.allowed_part_ids


def test_b1_strip_removes_conversation_h_claims_when_part_not_allowed() -> None:
    """Even a valid USER-H conversation claim is stripped if its part is denied."""
    claims = (
        AnswerClaim(
            claim_id="c_nickname",
            part_id="p2",
            text="CRM nickname is ORBIT.",
            evidence_refs=("H8",),
            claim_type="fact",
            evidence_kind="conversation",
        ),
        AnswerClaim(
            claim_id="c_annual",
            part_id="p1",
            text="User refuses annual billing.",
            evidence_refs=("H1",),
            claim_type="fact",
            evidence_kind="conversation",
        ),
    )
    stripped = strip_claims_outside_allowlist(claims, frozenset())
    assert stripped == ()


def test_safe_status_always_empties_claims() -> None:
    """_safe_status never preserves draft claims (collapse branch)."""
    analysis = _b1_conversation_recall()
    assessment = _unsupported_assessment()
    safe = _safe_status(analysis, assessment)
    assert safe.claims == ()
    assert safe.proposed_status is AnswerStatus.ABSTAINED
    assert set(safe.unanswered_part_ids) == {"p1", "p2"}


def test_quality_trace_branch_fields_are_internal_only() -> None:
    """New branch diagnostics stay on QualityTrace defaults, not AskResponse."""
    from app.api.schemas import AskResponse

    trace = QualityTrace(
        analysis_dump=None,
        retrieval_hits=(),
        assessment_summary=None,
        draft_claims=(),
        draft_validation_codes=(),
        verify_issue_codes=(),
        final_status="abstained",
        final_coverage=None,
        repaired=False,
        terminal_branch="b1_early_abstain_no_publishable",
        b1_active=True,
        b1_allowed_part_ids=(),
        answer_stage_ran=False,
        post_b1_claim_ids=(),
    )
    assert trace.terminal_branch == "b1_early_abstain_no_publishable"
    assert trace.answer_stage_ran is False
    assert "quality_trace" not in AskResponse.model_fields
    assert "terminal_branch" not in AskResponse.model_fields


def test_user_history_opens_verify_premise_not_documented_lookup() -> None:
    """USER-H candidacy admits verify_premise only; documented_lookup stays S-gated."""
    plan = build_b1_publication_plan(
        _b1_conversation_recall(),
        _unsupported_assessment(),
        user_history_available=True,
    )
    assert "p1" in plan.allowed_part_ids
    assert "p2" not in plan.allowed_part_ids
    assert plan.normal_publishable_part_ids == frozenset()
