"""Unit tests for direct-grounded projectors and publishability gates."""

from __future__ import annotations

from uuid import uuid4

from app.domain.enums import AnswerStatus
from app.services.answer_schemas import AnswerClaim
from app.services.direct_grounded import (
    DirectGroundedResult,
    candidate_is_publishable,
    to_evidence_assessment,
    to_query_analysis,
    to_structured_answer,
)
from app.services.evidence_schemas import (
    EvidenceLabel,
    EvidenceSupport,
    PartAssessment,
)
from app.understanding.schemas import (
    PartAnswerMode,
    QueryPart,
    SearchQuery,
    SourceMode,
)


def _label(*, text: str = "CatalogItem period total is 120 USD.") -> EvidenceLabel:
    """Build one S1-style label with an attested numeral."""
    return EvidenceLabel(
        label="S1",
        chunk_id=uuid4(),
        generation_id=uuid4(),
        document_id="catalog-item",
        document_version="1.0",
        section_anchor="totals",
        start_offset=0,
        end_offset=40,
        content_hash="a" * 64,
        excerpt=text,
        url="/v1/sources/catalog-item",
        support=EvidenceSupport.SUPPORTS,
    )


def _ordinary_result(*, label: EvidenceLabel) -> DirectGroundedResult:
    """Ordinary single-part grounded result citing S1."""
    return DirectGroundedResult(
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
                search_queries=(
                    SearchQuery(
                        text="CatalogItem period total",
                        language="en",
                        role="english",
                    ),
                ),
            ),
        ),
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
                text="CatalogItem period total is 120 USD.",
                evidence_refs=("S1",),
                claim_type="numeric",
            ),
        ),
        unanswered_part_ids=(),
        escalate_reason="none",
    )


def test_projectors_preserve_fields() -> None:
    """Projectors must map analysis, assessment, and answer without dropping ids."""
    label = _label()
    raw = _ordinary_result(label=label)
    analysis = to_query_analysis(raw, reasoning_effort="none")
    assessment = to_evidence_assessment(raw)
    structured = to_structured_answer(raw)
    assert analysis.parts[0].part_id == "p1"
    assert assessment.parts[0].selected_evidence_ids == ("S1",)
    assert structured.claims[0].evidence_refs == ("S1",)


def test_candidate_publishable_ordinary() -> None:
    """Ordinary validated candidate is publishable with nonempty assessment."""
    label = _label()
    raw = _ordinary_result(label=label)
    decision = candidate_is_publishable(
        raw,
        question="What is the CatalogItem period total?",
        labels=(label,),
        generation_id=label.generation_id,
        reasoning_effort="none",
    )
    assert decision.reject_reason is None
    assert decision.publishable is not None
    assert decision.publishable.assessment is not None
    assert decision.publishable.assessment.parts[0].support is EvidenceSupport.SUPPORTS


def test_candidate_rejects_escalate_and_bad_citation() -> None:
    """Escalate reason and invalid citations must discard the candidate."""
    label = _label()
    escalated = _ordinary_result(label=label).model_copy(
        update={"escalate_reason": "multipart_planning"}
    )
    decision = candidate_is_publishable(
        escalated,
        question="What is the CatalogItem period total?",
        labels=(label,),
        generation_id=label.generation_id,
        reasoning_effort="none",
    )
    assert decision.publishable is None
    assert decision.reject_reason == "escalate:multipart_planning"

    bad = _ordinary_result(label=label).model_copy(
        update={
            "claims": (
                AnswerClaim(
                    claim_id="c1",
                    part_id="p1",
                    text="CatalogItem period total is 120 USD.",
                    evidence_refs=("S99",),
                ),
            )
        }
    )
    decision2 = candidate_is_publishable(
        bad,
        question="What is the CatalogItem period total?",
        labels=(label,),
        generation_id=label.generation_id,
        reasoning_effort="none",
    )
    assert decision2.publishable is None
    assert decision2.reject_reason is not None
    assert decision2.reject_reason.startswith("validation:")


def test_candidate_rejects_need_recovery() -> None:
    """need_recovery forces FULL; direct path must not recover inline."""
    label = _label()
    raw = _ordinary_result(label=label).model_copy(update={"need_recovery": True})
    decision = candidate_is_publishable(
        raw,
        question="What is the CatalogItem period total?",
        labels=(label,),
        generation_id=label.generation_id,
        reasoning_effort="none",
    )
    assert decision.publishable is None
    assert decision.reject_reason == "need_recovery"
