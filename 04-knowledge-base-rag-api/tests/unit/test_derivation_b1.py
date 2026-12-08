"""Test B1 Gate1/Gate2 publication policy with neutral fixtures."""

from __future__ import annotations

from copy import deepcopy
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.domain.enums import AnswerStatus
from app.indexing.errors import IndexValidationError
from app.services.answer_schemas import AnswerClaim, StructuredAnswer
from app.services.evidence_schemas import (
    EvidenceAssessment,
    EvidenceLabel,
    EvidenceSupport,
    PartAssessment,
)
from app.understanding.codes import AnalysisStructureCode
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
from app.understanding.validation import is_b1_active, validate_analysis_output
from app.validation.derivation_permission import (
    build_b1_publication_plan,
    strip_claims_outside_allowlist,
)
from app.validation.hypothesis_coverage import apply_hypothesis_coverage
from app.validation.statuses import has_validated_conflict, resolve_business_status


def _sq(text: str = "q") -> tuple[SearchQuery, ...]:
    """One English search query."""
    return (SearchQuery(text=text, language="en", role="english"),)


def _ordinary_lookup() -> QueryAnalysis:
    """Non-B1 ordinary documented lookup."""
    return QueryAnalysis(
        resolved_question="What is the CatalogItem period total?",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        parts=(
            QueryPart(
                part_id="p1",
                text="CatalogItem period total",
                answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                search_queries=_sq("CatalogItem period total"),
            ),
        ),
        constraints=(),
    )


def _b1_valid(*, premise: str = "7") -> QueryAnalysis:
    """Canonical verify + documented result split."""
    return QueryAnalysis(
        resolved_question="Assuming CatalogItem rate is 7, what is the documented total?",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        constraints=(
            ConstraintMention(
                constraint_id="c_premise",
                kind=ConstraintKind.HYPOTHESIS,
                usage_role=ConstraintUsageRole.FACT_TO_VERIFY,
                text=premise,
                provenance="user_question",
            ),
            ConstraintMention(
                constraint_id="c_result",
                kind=ConstraintKind.ASSERTION,
                usage_role=ConstraintUsageRole.REQUESTED_RESULT,
                text="documented period total",
                provenance="user_question",
            ),
        ),
        parts=(
            QueryPart(
                part_id="p_verify",
                text="Verify CatalogItem rate premise",
                answer_mode=PartAnswerMode.VERIFY_PREMISE,
                scoped_constraint_ids=("c_premise",),
                search_queries=_sq(f"CatalogItem rate {premise}"),
            ),
            QueryPart(
                part_id="p_result",
                text="Documented CatalogItem period total",
                answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                scoped_constraint_ids=("c_result",),
                search_queries=_sq("CatalogItem period total documented"),
            ),
        ),
    )


def _assessment(
    *rows: tuple[str, EvidenceSupport, tuple[str, ...]],
) -> EvidenceAssessment:
    """Build assessment rows as (part_id, support, selected_ids)."""
    parts = tuple(
        PartAssessment(
            part_id=part_id,
            support=support,
            selected_evidence_ids=selected,
            conflict_groups=(),
        )
        for part_id, support, selected in rows
    )
    return EvidenceAssessment(parts=parts)


def _label(tag: str = "S1") -> EvidenceLabel:
    """Minimal evidence label."""
    return EvidenceLabel(
        label=tag,
        chunk_id=uuid4(),
        generation_id=uuid4(),
        document_id="catalog-doc",
        document_version="1",
        section_anchor="rates",
        start_offset=0,
        end_offset=20,
        content_hash="a" * 64,
        excerpt="CatalogItem period total is 98.",
        url="https://example.test/doc",
    )


def test_ordinary_lookup_not_b1_active() -> None:
    """Ordinary documented lookup does not activate B1 policy."""
    analysis = _ordinary_lookup()
    assert is_b1_active(analysis) is False
    validate_analysis_output(
        analysis,
        original_question="What is the CatalogItem period total?",
    )
    plan = build_b1_publication_plan(
        analysis,
        _assessment(("p1", EvidenceSupport.SUPPORTS, ("S1",))),
    )
    assert plan.b1_active is False
    assert plan.allowed_part_ids == frozenset()


def test_hypothesis_on_documented_lookup_rejected() -> None:
    """Hypothesis / fact_to_verify must not scope into documented_lookup."""
    analysis = _b1_valid()
    bad = analysis.model_copy(
        update={
            "parts": (
                QueryPart(
                    part_id="p_bad",
                    text="bad",
                    answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                    scoped_constraint_ids=("c_premise",),
                    search_queries=_sq(),
                ),
                analysis.parts[1],
            )
        }
    )
    with pytest.raises(IndexValidationError) as caught:
        validate_analysis_output(bad, original_question=analysis.resolved_question)
    assert caught.value.args[0] in {
        AnalysisStructureCode.DOCUMENTED_LOOKUP_SCOPE_INVALID.value,
        AnalysisStructureCode.FACT_TO_VERIFY_UNSCOPED.value,
        AnalysisStructureCode.B1_STRUCTURE_INCOMPLETE.value,
    }


def test_verify_plus_documented_split_valid() -> None:
    """Canonical B1 split passes Gate1."""
    analysis = _b1_valid()
    validate_analysis_output(analysis, original_question=analysis.resolved_question)
    assert is_b1_active(analysis) is True


def test_hypothesis_turn_without_requested_result_rejected() -> None:
    """B1 knowledge turn cannot omit requested_result."""
    analysis = QueryAnalysis(
        resolved_question="Assuming rate is 7, is that correct?",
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
                part_id="p_verify",
                text="verify",
                answer_mode=PartAnswerMode.VERIFY_PREMISE,
                scoped_constraint_ids=("c_premise",),
                search_queries=_sq(),
            ),
        ),
    )
    with pytest.raises(IndexValidationError) as caught:
        validate_analysis_output(analysis, original_question=analysis.resolved_question)
    assert caught.value.args[0] == AnalysisStructureCode.REQUESTED_RESULT_MISSING.value


def test_requested_result_on_verify_premise_rejected() -> None:
    """REQUESTED_RESULT cannot scope to verify_premise."""
    analysis = _b1_valid()
    bad = analysis.model_copy(
        update={
            "parts": (
                QueryPart(
                    part_id="p_verify",
                    text="verify",
                    answer_mode=PartAnswerMode.VERIFY_PREMISE,
                    scoped_constraint_ids=("c_premise", "c_result"),
                    search_queries=_sq(),
                ),
                analysis.parts[1],
            )
        }
    )
    with pytest.raises(IndexValidationError):
        validate_analysis_output(bad, original_question=analysis.resolved_question)


def test_missing_required_fields_fail_parse() -> None:
    """Required B1 fields have no silent defaults."""
    with pytest.raises(ValidationError):
        ConstraintMention(
            kind=ConstraintKind.ASSERTION,
            text="7",
            provenance="user_question",
        )  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        QueryPart(
            part_id="p1",
            text="q",
            search_queries=_sq(),
        )  # type: ignore[call-arg]


def test_gate2_noop_and_publishable_allowlist() -> None:
    """B1 plan is no-op when inactive; publishable requires SUPPORTS + selected ids."""
    ordinary = _ordinary_lookup()
    assessment = _assessment(("p1", EvidenceSupport.SUPPORTS, ("S1",)))
    before = deepcopy(assessment)
    plan = build_b1_publication_plan(ordinary, assessment)
    assert plan.b1_active is False
    assert assessment == before

    analysis = _b1_valid()
    assessment_b1 = _assessment(
        ("p_verify", EvidenceSupport.SUPPORTS, ("S1",)),
        ("p_result", EvidenceSupport.RELATED_ONLY, ()),
    )
    before_b1 = deepcopy(assessment_b1)
    plan_b1 = build_b1_publication_plan(analysis, assessment_b1)
    assert assessment_b1 == before_b1
    assert plan_b1.normal_publishable_part_ids == frozenset({"p_verify"})
    assert "p_result" not in plan_b1.normal_publishable_part_ids
    for record in plan_b1.permissions:
        assert record.calculation_allowed is False


def test_strip_nonpublishable_claims_and_partial_coverage() -> None:
    """Claims outside allowlist are removed; coverage becomes partial."""
    analysis = _b1_valid()
    assessment = _assessment(
        ("p_verify", EvidenceSupport.SUPPORTS, ("S1",)),
        ("p_result", EvidenceSupport.SUPPORTS, ("S2",)),
    )
    build_b1_publication_plan(analysis, assessment)
    allowed = frozenset({"p_verify"})
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p_verify",
                text="Premise rate differs from documentation.",
                evidence_refs=("S1",),
                claim_type="fact",
            ),
            AnswerClaim(
                claim_id="c2",
                part_id="p_result",
                text="Documented total is 98.",
                evidence_refs=("S2",),
                claim_type="numeric",
            ),
        ),
        unanswered_part_ids=(),
        clarification_question=None,
        conflicting_evidence_ids=(),
        answer_structure="claims",
    )
    stripped = answer.model_copy(
        update={"claims": strip_claims_outside_allowlist(answer.claims, allowed)}
    )
    assert {claim.part_id for claim in stripped.claims} == {"p_verify"}
    labels = (_label("S1"), _label("S2"))
    recomputed = apply_hypothesis_coverage(
        analysis,
        stripped,
        assessment,
        labels,
    )
    assert recomputed.proposed_status is AnswerStatus.PARTIAL
    assert "p_result" in recomputed.unanswered_part_ids


def test_valid_conflict_parts_enter_allowlist() -> None:
    """Validated conflict groups contribute conflict_publishable_part_ids."""
    analysis = _b1_valid()
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p_verify",
                support=EvidenceSupport.CONFLICTING,
                selected_evidence_ids=("S1", "S2"),
                conflict_groups=(("S1", "S2"),),
            ),
            PartAssessment(
                part_id="p_result",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=("S3",),
            ),
        )
    )
    labels = {
        "S1": _label("S1").model_copy(update={"document_id": "doc-a"}),
        "S2": _label("S2").model_copy(update={"document_id": "doc-b"}),
        "S3": _label("S3"),
    }
    assert has_validated_conflict(assessment, labels) is True
    plan = build_b1_publication_plan(analysis, assessment)
    assert "p_verify" in plan.conflict_publishable_part_ids
    assert "p_result" in plan.normal_publishable_part_ids
    assert plan.allowed_part_ids == (
        plan.normal_publishable_part_ids | plan.conflict_publishable_part_ids
    )


def test_hypothesis_alone_is_not_conflict() -> None:
    """Hypothesis without validated groups never becomes conflict."""
    analysis = _b1_valid()
    assessment = _assessment(
        ("p_verify", EvidenceSupport.SUPPORTS, ("S1",)),
        ("p_result", EvidenceSupport.SUPPORTS, ("S2",)),
    )
    status = resolve_business_status(analysis, assessment)
    assert status is not AnswerStatus.CONFLICT


def test_user_parameter_does_not_activate_b1() -> None:
    """user_parameter alone does not activate B1 publication policy."""
    analysis = QueryAnalysis(
        resolved_question="How many CatalogItem seats for 11 users?",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        constraints=(
            ConstraintMention(
                constraint_id="c_param",
                kind=ConstraintKind.ASSERTION,
                usage_role=ConstraintUsageRole.USER_PARAMETER,
                text="11",
                provenance="user_question",
            ),
        ),
        parts=(
            QueryPart(
                part_id="p1",
                text="CatalogItem seats",
                answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                search_queries=_sq(),
            ),
        ),
    )
    assert is_b1_active(analysis) is False
    validate_analysis_output(analysis, original_question=analysis.resolved_question)
