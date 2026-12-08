"""Synthetic matrix for deterministic business status resolution."""

from typing import Literal
from uuid import uuid4

from app.domain.enums import AnswerStatus
from app.services.answer_schemas import AnswerClaim, StructuredAnswer
from app.services.evidence_schemas import (
    EvidenceAssessment,
    EvidenceLabel,
    EvidenceSupport,
    PartAssessment,
)
from app.understanding.schemas import (
    PartAnswerMode,
    QueryAnalysis,
    QueryPart,
    SearchQuery,
    SourceMode,
)
from app.validation.statuses import (
    check_status_invariants,
    has_validated_conflict,
    resolve_business_status,
)


def _part(part_id: str) -> QueryPart:
    """Build one analysis part."""
    return QueryPart(
        part_id=part_id,
        text=part_id,
        answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
        search_queries=(SearchQuery(text=part_id, language="en", role="english"),),
    )


def _analysis(
    *part_ids: str,
    source_mode: SourceMode = SourceMode.KNOWLEDGE,
    topic_action: Literal["continue", "switch", "clarify"] = "continue",
    clarification: str | None = None,
    ambiguities: tuple[str, ...] = (),
) -> QueryAnalysis:
    """Build a minimal query analysis."""
    parts = tuple(_part(part_id) for part_id in part_ids) or (_part("p1"),)
    return QueryAnalysis(
        resolved_question="q",
        detected_language="en",
        answer_language="en",
        source_mode=source_mode,
        goals=("explain",),
        parts=parts,
        ambiguities=ambiguities,
        clarification_question=clarification,
        topic_action=topic_action,
    )


def _label(tag: str, document_id: str) -> EvidenceLabel:
    """Build one evidence label bound to a document id."""
    return EvidenceLabel(
        label=tag,
        chunk_id=uuid4(),
        generation_id=uuid4(),
        document_id=document_id,
        document_version="1.0",
        section_anchor="a",
        start_offset=0,
        end_offset=10,
        content_hash="a" * 64,
        excerpt="excerpt",
        url="https://example.test/doc",
    )


def _assessment(*parts: PartAssessment) -> EvidenceAssessment:
    """Wrap part assessments."""
    return EvidenceAssessment(parts=parts)


def test_full_coverage_answered() -> None:
    """All supported parts resolve to answered."""
    analysis = _analysis("p1", "p2")
    assessment = _assessment(
        PartAssessment(
            part_id="p1", support=EvidenceSupport.SUPPORTS, selected_evidence_ids=("S1",)
        ),
        PartAssessment(
            part_id="p2", support=EvidenceSupport.SUPPORTS, selected_evidence_ids=("S2",)
        ),
    )
    assert resolve_business_status(analysis, assessment) is AnswerStatus.ANSWERED


def test_partial_and_zero_coverage() -> None:
    """Mixed and empty support map to partial and abstained."""
    analysis = _analysis("p1", "p2")
    partial = _assessment(
        PartAssessment(
            part_id="p1", support=EvidenceSupport.SUPPORTS, selected_evidence_ids=("S1",)
        ),
        PartAssessment(part_id="p2", support=EvidenceSupport.RELATED_ONLY),
    )
    zero = _assessment(
        PartAssessment(part_id="p1", support=EvidenceSupport.IRRELEVANT),
        PartAssessment(part_id="p2", support=EvidenceSupport.RELATED_ONLY),
    )
    assert resolve_business_status(analysis, partial) is AnswerStatus.PARTIAL
    assert resolve_business_status(analysis, zero) is AnswerStatus.ABSTAINED


def test_related_only_not_support() -> None:
    """related_only never counts as coverage."""
    analysis = _analysis("p1")
    assessment = _assessment(
        PartAssessment(
            part_id="p1", support=EvidenceSupport.RELATED_ONLY, selected_evidence_ids=("S1",)
        )
    )
    assert resolve_business_status(analysis, assessment) is AnswerStatus.ABSTAINED


def test_clarification_and_interaction_paths() -> None:
    """Clarification and interaction bypass factual conflict/coverage rules."""
    clarify = _analysis(
        "p1",
        topic_action="clarify",
        clarification="Which plan?",
        ambiguities=("plan",),
    )
    interaction = _analysis("p1", source_mode=SourceMode.INTERACTION)
    assessment = _assessment(PartAssessment(part_id="p1", support=EvidenceSupport.IRRELEVANT))
    assert resolve_business_status(clarify, assessment) is AnswerStatus.CLARIFICATION
    assert resolve_business_status(interaction, assessment) is AnswerStatus.INTERACTION


def test_user_hypothesis_without_groups_not_conflict() -> None:
    """CONFLICTING without validated groups must not publish conflict."""
    analysis = _analysis("p1")
    assessment = _assessment(
        PartAssessment(
            part_id="p1",
            support=EvidenceSupport.CONFLICTING,
            conflict_groups=(),
            selected_evidence_ids=("S1",),
        )
    )
    labels = {"S1": _label("S1", "doc-a")}
    assert has_validated_conflict(assessment, labels) is False
    assert resolve_business_status(analysis, assessment, labels=labels) is not AnswerStatus.CONFLICT


def test_valid_equal_authority_conflict() -> None:
    """Two distinct document refs in a conflict group publish conflict."""
    analysis = _analysis("p1")
    assessment = _assessment(
        PartAssessment(
            part_id="p1",
            support=EvidenceSupport.CONFLICTING,
            conflict_groups=(("S1", "S2"),),
            selected_evidence_ids=("S1", "S2"),
        )
    )
    labels = {"S1": _label("S1", "doc-a"), "S2": _label("S2", "doc-b")}
    assert resolve_business_status(analysis, assessment, labels=labels) is AnswerStatus.CONFLICT


def test_duplicate_source_group_not_conflict() -> None:
    """Two refs from the same document id do not validate as conflict."""
    analysis = _analysis("p1")
    assessment = _assessment(
        PartAssessment(
            part_id="p1",
            support=EvidenceSupport.CONFLICTING,
            conflict_groups=(("S1", "S2"),),
        )
    )
    labels = {"S1": _label("S1", "doc-a"), "S2": _label("S2", "doc-a")}
    assert has_validated_conflict(assessment, labels) is False
    assert resolve_business_status(analysis, assessment, labels=labels) is not AnswerStatus.CONFLICT


def test_answerer_conflict_without_group_rejected() -> None:
    """Answerer-proposed conflict without validated groups fails invariants."""
    analysis = _analysis("p1")
    assessment = _assessment(
        PartAssessment(
            part_id="p1", support=EvidenceSupport.SUPPORTS, selected_evidence_ids=("S1",)
        )
    )
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.CONFLICT,
        conflicting_evidence_ids=("S1", "S2"),
    )
    labels = {"S1": _label("S1", "doc-a"), "S2": _label("S2", "doc-b")}
    issues = check_status_invariants(answer, analysis, assessment, labels)
    assert issues


def test_assessment_conflicting_without_group_rejected() -> None:
    """Assessment CONFLICTING alone is insufficient for conflict status."""
    analysis = _analysis("p1")
    assessment = _assessment(PartAssessment(part_id="p1", support=EvidenceSupport.CONFLICTING))
    answer = StructuredAnswer(proposed_status=AnswerStatus.CONFLICT)
    assert check_status_invariants(answer, analysis, assessment, {})


def test_unanswered_aligned_with_coverage() -> None:
    """ANSWERED with unanswered parts is invalid."""
    analysis = _analysis("p1", "p2")
    assessment = _assessment(
        PartAssessment(
            part_id="p1", support=EvidenceSupport.SUPPORTS, selected_evidence_ids=("S1",)
        ),
        PartAssessment(
            part_id="p2", support=EvidenceSupport.SUPPORTS, selected_evidence_ids=("S2",)
        ),
    )
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(claim_id="c1", part_id="p1", text="a", evidence_refs=("S1",)),
            AnswerClaim(claim_id="c2", part_id="p2", text="b", evidence_refs=("S2",)),
        ),
        unanswered_part_ids=("p2",),
    )
    assert check_status_invariants(answer, analysis, assessment)


def test_interaction_not_through_factual_resolver_claims() -> None:
    """Interaction with claims is invalid."""
    analysis = _analysis("p1", source_mode=SourceMode.INTERACTION)
    assessment = _assessment(PartAssessment(part_id="p1", support=EvidenceSupport.IRRELEVANT))
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.INTERACTION,
        claims=(AnswerClaim(claim_id="c1", part_id="p1", text="hi", evidence_refs=("S1",)),),
    )
    assert check_status_invariants(answer, analysis, assessment)
