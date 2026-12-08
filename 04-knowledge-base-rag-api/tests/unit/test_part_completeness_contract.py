"""Red/green tests for QueryPart-as-slot completeness without a parallel SlotPlan.

Neutral synthetics only - no corpus product names, plan prices, or playbook IDs.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from app.domain.enums import AnswerStatus
from app.indexing.errors import IndexValidationError
from app.services.answer_schemas import AnswerClaim, StructuredAnswer
from app.services.evidence_schemas import (
    EvidenceAssessment,
    EvidenceSupport,
    PartAssessment,
)
from app.understanding.codes import AnalysisStructureCode
from app.understanding.schemas import (
    PartAnswerMode,
    QueryAnalysis,
    QueryPart,
    SearchQuery,
    SourceMode,
)
from app.understanding.validation import validate_analysis_output
from app.validation.derivation_permission import B1PublicationPlan
from app.validation.hypothesis_coverage import (
    completeness_target_part_ids,
    covered_part_ids,
    knowledge_publishable_part_ids,
    recompute_claim_coverage,
    uncovered_publishable_part_ids,
)


def _part(part_id: str, text: str) -> QueryPart:
    """Build one neutral documented-lookup QueryPart for tests."""
    return QueryPart(
        part_id=part_id,
        text=text,
        answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
        search_queries=(SearchQuery(text=text, language="en"),),
    )


def _knowledge_compare(*, parts: tuple[QueryPart, ...]) -> QueryAnalysis:
    """Build a knowledge-mode compare analysis over the given parts."""
    return QueryAnalysis(
        resolved_question="Compare alpha monthly fee and beta monthly fee before taxes.",
        detected_language="en",
        answer_language="en",
        retrieval_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("compare",),
        parts=parts,
        risk_tags=("numeric_or_unit_sensitive",),
        topic_action="continue",
    )


def _supports_assessment(*part_ids: str) -> EvidenceAssessment:
    """Mark each part_id as SUPPORTS with a synthetic selected S-label."""
    return EvidenceAssessment(
        parts=tuple(
            PartAssessment(
                part_id=part_id,
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=(f"S{index}",),
                missing_conditions=(),
                conflict_groups=(),
                need_recovery=False,
            )
            for index, part_id in enumerate(part_ids, start=1)
        ),
        need_recovery=False,
    )


def test_mixed_summarize_requires_both_answer_modes() -> None:
    """Mixed summarize with only documented_lookup parts fails typed mode-mix validation."""
    analysis = QueryAnalysis(
        resolved_question="Summarize nickname and documented monthly price.",
        detected_language="en",
        answer_language="en",
        retrieval_language="en",
        source_mode=SourceMode.MIXED,
        goals=("summarize",),
        parts=(
            _part("nickname", "user nickname from conversation"),
            _part("monthly", "documented monthly price"),
        ),
        topic_action="continue",
    )
    with pytest.raises(IndexValidationError) as exc:
        validate_analysis_output(analysis, original_question=analysis.resolved_question)
    assert AnalysisStructureCode.SUMMARIZE_PARTS_MODE_MIX_REQUIRED.value in str(exc.value)


def test_compare_goal_with_one_part_fails_atomic_validation() -> None:
    """Typed compare goal requires at least two QueryPart slots (no text/regex heuristics)."""
    analysis = _knowledge_compare(
        parts=(_part("bundled", "alpha and beta monthly fees"),),
    )
    with pytest.raises(IndexValidationError) as exc:
        validate_analysis_output(analysis, original_question=analysis.resolved_question)
    assert AnalysisStructureCode.COMPARE_PARTS_NOT_ATOMIC.value in str(exc.value)


def test_compare_goal_with_two_parts_validates() -> None:
    """Split compare sides into independent QueryParts passes structural validation."""
    analysis = _knowledge_compare(
        parts=(
            _part("alpha_fee", "alpha monthly fee before taxes"),
            _part("beta_fee", "beta monthly fee before taxes"),
        ),
    )
    out = validate_analysis_output(analysis, original_question=analysis.resolved_question)
    assert len(out.parts) == 2


def test_completeness_targets_include_conversation_when_history_present() -> None:
    """With USER history, conversation-mode parts join completeness targets."""
    analysis = QueryAnalysis(
        resolved_question="Remind me the preferred alias.",
        detected_language="en",
        answer_language="en",
        retrieval_language="en",
        source_mode=SourceMode.CONVERSATION,
        goals=("summarize",),
        parts=(_part("alias", "preferred alias from conversation"),),
        topic_action="continue",
    )
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="alias",
                support=EvidenceSupport.RELATED_ONLY,
                selected_evidence_ids=(),
                need_recovery=False,
            ),
        ),
        need_recovery=False,
    )
    publication = B1PublicationPlan(
        b1_active=False,
        permissions=(),
        normal_publishable_part_ids=frozenset(),
        conflict_publishable_part_ids=frozenset(),
        allowed_part_ids=frozenset(),
    )
    targets = completeness_target_part_ids(
        analysis,
        publication,
        assessment,
        user_history_available=True,
    )
    assert targets == frozenset({"alias"})


def test_knowledge_publishable_uses_assessment_when_b1_inactive() -> None:
    """Non-B1 turns still expose covering+selected parts for completeness checks."""
    assessment = _supports_assessment("alpha_fee", "beta_fee")
    publication = B1PublicationPlan(
        b1_active=False,
        permissions=(),
        normal_publishable_part_ids=frozenset(),
        conflict_publishable_part_ids=frozenset(),
        allowed_part_ids=frozenset(),
    )
    assert knowledge_publishable_part_ids(publication, assessment) == frozenset(
        {"alpha_fee", "beta_fee"}
    )


def test_uncovered_ignores_non_publishable_parts() -> None:
    """Parts outside the publishable set are not completeness gaps."""
    analysis = _knowledge_compare(
        parts=(
            _part("alpha_fee", "alpha monthly fee before taxes"),
            _part("beta_fee", "beta monthly fee before taxes"),
        ),
    )
    assessment = _supports_assessment("alpha_fee", "beta_fee")
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.PARTIAL,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="alpha_fee",
                text="Alpha costs USD 10 per month before taxes.",
                evidence_refs=("S1",),
                evidence_kind="knowledge",
            ),
        ),
        unanswered_part_ids=("beta_fee",),
        clarification_question=None,
        conflicting_evidence_ids=(),
        answer_structure="claims",
    )
    missing = uncovered_publishable_part_ids(
        analysis,
        answer,
        assessment,
        publishable_part_ids=frozenset({"alpha_fee"}),
    )
    assert missing == ()


def test_uncovered_publishable_parts_detect_omitted_supported_slot() -> None:
    """Knowledge-publishable part without a claim is an incompleteness signal."""
    analysis = _knowledge_compare(
        parts=(
            _part("alpha_fee", "alpha monthly fee before taxes"),
            _part("beta_fee", "beta monthly fee before taxes"),
        ),
    )
    assessment = _supports_assessment("alpha_fee", "beta_fee")
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.PARTIAL,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="alpha_fee",
                text="Alpha costs USD 10 per month before taxes.",
                evidence_refs=("S1",),
                evidence_kind="knowledge",
            ),
        ),
        unanswered_part_ids=("beta_fee",),
        clarification_question=None,
        conflicting_evidence_ids=(),
        answer_structure="claims",
    )
    publishable = frozenset({"alpha_fee", "beta_fee"})
    missing = uncovered_publishable_part_ids(
        analysis,
        answer,
        assessment,
        publishable_part_ids=publishable,
    )
    assert missing == ("beta_fee",)
    covered = covered_part_ids(analysis, answer, assessment)
    assert covered == ("alpha_fee",)


def test_recompute_keeps_partial_when_publishable_part_omitted() -> None:
    """Coverage owner stays canonical: omit → PARTIAL, never silent ANSWERED."""
    analysis = _knowledge_compare(
        parts=(
            _part("alpha_fee", "alpha monthly fee before taxes"),
            _part("beta_fee", "beta monthly fee before taxes"),
        ),
    )
    assessment = _supports_assessment("alpha_fee", "beta_fee")
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="alpha_fee",
                text="Alpha costs USD 10 per month before taxes.",
                evidence_refs=("S1",),
                evidence_kind="knowledge",
            ),
        ),
        unanswered_part_ids=(),
        clarification_question=None,
        conflicting_evidence_ids=(),
        answer_structure="claims",
    )
    recomputed = recompute_claim_coverage(analysis, answer, assessment)
    assert recomputed.proposed_status is AnswerStatus.PARTIAL
    assert recomputed.unanswered_part_ids == ("beta_fee",)


def test_quality_trace_records_missing_publishable_parts_internally() -> None:
    """Completeness diagnostics live on QualityTrace, never AskResponse fields."""
    from app.api.schemas import AskResponse
    from app.services.ask_pipeline import QualityTrace

    trace = QualityTrace(
        analysis_dump=None,
        retrieval_hits=(),
        assessment_summary=None,
        draft_claims=(),
        draft_validation_codes=(),
        verify_issue_codes=(),
        final_status="partial",
        final_coverage=None,
        repaired=False,
        missing_publishable_part_ids=("beta_fee",),
    )
    assert trace.missing_publishable_part_ids == ("beta_fee",)
    assert "missing_publishable_part_ids" not in AskResponse.model_fields
    assert "quality_trace" not in AskResponse.model_fields
    assert "b1_allowed_part_ids" not in AskResponse.model_fields


def test_ask_response_mapping_still_omits_completeness_diagnostics() -> None:
    """map_ask_result must not leak completeness taxonomy into the public DTO."""
    from app.api.mapping import map_ask_result
    from app.domain.enums import AnswerStatus
    from app.services.answer_schemas import CoverageSummary, PublishedAnswer
    from app.services.ask_pipeline import AskResult, QualityTrace

    published = PublishedAnswer(
        status=AnswerStatus.PARTIAL,
        grounded=True,
        coverage=CoverageSummary(
            answered_parts=1,
            total_parts=2,
            unanswered_part_ids=("beta_fee",),
        ),
        unanswered_parts=("beta_fee",),
    )
    quality = QualityTrace(
        analysis_dump={"goals": ["compare"]},
        retrieval_hits=(),
        assessment_summary={"beta_fee": "supports"},
        draft_claims=(),
        draft_validation_codes=("validation_missing_publishable_part",),
        verify_issue_codes=(),
        final_status="partial",
        final_coverage={"unanswered_part_ids": ["beta_fee"]},
        repaired=True,
        b1_active=True,
        b1_allowed_part_ids=("alpha_fee", "beta_fee"),
        missing_publishable_part_ids=("beta_fee",),
        terminal_branch="completeness_repair_partial",
    )
    result = AskResult(
        answer=published,
        analysis=None,
        retrieval=None,
        assessment=None,
        quality_trace=quality,
    )
    response = map_ask_result(result, request_id=str(uuid4()))
    dumped = response.model_dump(mode="json")
    blob = str(dumped)
    assert "quality_trace" not in dumped
    assert "missing_publishable_part_ids" not in dumped
    assert "b1_allowed_part_ids" not in dumped
    assert "validation_missing_publishable_part" not in blob
    assert "completeness_repair_partial" not in blob
    assert response.unanswered_parts == ["beta_fee"]
