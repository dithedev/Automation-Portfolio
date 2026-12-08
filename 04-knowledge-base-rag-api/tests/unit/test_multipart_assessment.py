"""Verify multi-part attribution, assessment gates, and recovery bounds."""

from uuid import uuid4

import pytest

from app.domain.enums import AnswerStatus
from app.indexing.errors import IndexValidationError
from app.retrieval.models import HydratedChunk, PackedEvidence, RankedHit, ScoreType, SearchMode
from app.retrieval.multipart import attribute_hits, collect_dense_texts, part_queries
from app.services.answer_schemas import AnswerClaim, StructuredAnswer
from app.services.evidence import (
    assign_labels,
    default_supports_assessment,
    should_assess,
    validate_assessment_ids,
)
from app.services.evidence_schemas import EvidenceAssessment, EvidenceSupport, PartAssessment
from app.services.verification import should_verify
from app.texts.answering import VALIDATION_NEW_EVIDENCE
from app.understanding.risk_router import (
    CallBudget,
    TurnSignals,
    remaining_calls,
    select_call_budget,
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
from app.validation.pipeline import validate_structured_answer
from app.validation.statuses import grounded_allowed
from tests.support.stub_llm import StubLlmProvider


def _part(part_id: str, text: str) -> QueryPart:
    """Build one analysis part with original and English queries."""
    return QueryPart(
        part_id=part_id,
        text=text,
        answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
        search_queries=(
            SearchQuery(text=text, language="en", role="original"),
            SearchQuery(text=text, language="en", role="english"),
        ),
    )


def _analysis(*parts: QueryPart, **updates: object) -> QueryAnalysis:
    """Build a knowledge-mode analysis around the given parts."""
    base = QueryAnalysis(
        resolved_question="multi",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        parts=parts or (_part("p1", "Team annual"),),
    )
    return base.model_copy(update=updates) if updates else base


def _hit(*, part_id: str | None = None) -> RankedHit:
    """Build one minimal ranked hit for packing and label tests."""
    return RankedHit(
        chunk_id=uuid4(),
        score=1.0,
        score_type=ScoreType.RRF,
        generation_id=uuid4(),
        document_id="plans-overview",
        document_version="1",
        section_id=uuid4(),
        section_anchor="plan-table",
        authority="canonical",
        content_hash="a" * 64,
        start_offset=0,
        end_offset=10,
        part_id=part_id,
    )


def test_part_queries_and_dense_batch_dedupe() -> None:
    """Dense texts across parts are deduplicated for one embedding batch."""
    parts = (
        _part("p1", "Team annual"),
        _part("p2", "Team annual"),
        _part("p3", "Slack private"),
    )
    assert part_queries(parts[0])[1] == "Team annual"
    assert collect_dense_texts(parts) == ("Team annual", "Slack private")


def test_attribute_hits_sets_part_id() -> None:
    """Every ranked hit receives the originating part identifier."""
    hits = attribute_hits((_hit(),), part_id="p2")
    assert hits[0].part_id == "p2"


def _packed(*hits: RankedHit, text: str = "Synthetic evidence text.") -> PackedEvidence:
    """Build a compact packed evidence set from ranked hits."""
    items = tuple(
        HydratedChunk(
            hit=hit,
            text=text,
            token_count=8,
            kind="paragraph",
            document_row_id=uuid4(),
        )
        for hit in hits
    )
    return PackedEvidence(
        generation_id=uuid4(),
        collection_name="c",
        mode=SearchMode.HYBRID,
        items=items,
        token_count=8 * len(items),
    )


def test_should_assess_skip_and_trigger() -> None:
    """Single compact pool skips assessment; multi-part and risks trigger it."""
    packed = _packed(_hit())
    simple = _analysis(_part("p1", "Team annual"))
    assert should_assess(simple, packed, token_budget=4500) is False

    multi = _analysis(_part("p1", "a"), _part("p2", "b"), risk_tags=("multi_source",))
    assert should_assess(multi, packed, token_budget=4500) is True

    negation = _analysis(
        constraints=(
            ConstraintMention(
                constraint_id="c_neg",
                kind=ConstraintKind.NEGATION,
                usage_role=ConstraintUsageRole.OTHER,
                text="not",
                provenance="user_question",
            ),
        )
    )
    assert should_assess(negation, packed, token_budget=4500) is True


def test_assessment_allowlist_strips_unknown_ids() -> None:
    """Unknown assessment IDs are stripped; empty SUPPORTS demotes to IRRELEVANT."""
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=("S1", "S99"),
                conflict_groups=(("S1", "S98"), ("S97",)),
            ),
        )
    )
    cleaned = validate_assessment_ids(assessment, allowed_ids=frozenset({"S1"}))
    assert cleaned.parts[0].selected_evidence_ids == ("S1",)
    assert cleaned.parts[0].conflict_groups == (("S1",),)
    assert cleaned.parts[0].support is EvidenceSupport.SUPPORTS

    emptied = validate_assessment_ids(
        EvidenceAssessment(
            parts=(
                PartAssessment(
                    part_id="p1",
                    support=EvidenceSupport.SUPPORTS,
                    selected_evidence_ids=("S99",),
                ),
            )
        ),
        allowed_ids=frozenset({"S1"}),
    )
    assert emptied.parts[0].selected_evidence_ids == ()
    assert emptied.parts[0].support is EvidenceSupport.IRRELEVANT


def test_recovery_query_cap_and_budget_accounting() -> None:
    """Recovery queries are capped at two and budgets expose remaining calls."""
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.IRRELEVANT,
                need_recovery=True,
            ),
        ),
        need_recovery=True,
        recovery_queries=("one", "two", "three"),
    )
    assert len(assessment.recovery_queries) == 2
    budget = select_call_budget(
        TurnSignals(question_chars=10, part_count=2, risk_tag_count=1),
        analysis_effort="none",
    )
    assert budget.max_calls >= 3
    assert remaining_calls(CallBudget(max_calls=4, analysis_effort="none"), spent=3) == 1


def test_labels_and_default_assessment() -> None:
    """Backend S-labels are stable and default assessment marks supports."""
    generation = uuid4()
    hit = _hit()
    hit = hit.model_copy(update={"generation_id": generation, "part_id": "p1"})
    packed = PackedEvidence(
        generation_id=generation,
        collection_name="c",
        mode=SearchMode.HYBRID,
        items=(
            HydratedChunk(
                hit=hit,
                text="Team annual is USD 240.",
                token_count=8,
                kind="paragraph",
                document_row_id=uuid4(),
            ),
        ),
        token_count=8,
    )
    labels = assign_labels(packed)
    assert labels[0].label == "S1"
    assert labels[0].url.startswith("/v1/sources/plans-overview?")
    assessment = default_supports_assessment(_analysis(), packed)
    assert assessment.parts[0].support is EvidenceSupport.SUPPORTS
    assert "S1" in assessment.parts[0].selected_evidence_ids


def test_validation_numbers_citations_and_related_only() -> None:
    """Deterministic validation rejects related_only-only claims and bad numbers."""
    generation = uuid4()
    hit = _hit().model_copy(update={"generation_id": generation})
    packed = PackedEvidence(
        generation_id=generation,
        collection_name="c",
        mode=SearchMode.HYBRID,
        items=(
            HydratedChunk(
                hit=hit,
                text="Team annual is USD 240.",
                token_count=8,
                kind="paragraph",
                document_row_id=uuid4(),
            ),
        ),
        token_count=8,
    )
    labels = assign_labels(
        packed,
        support_by_chunk={str(hit.chunk_id): EvidenceSupport.RELATED_ONLY},
    )
    analysis = _analysis()
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.RELATED_ONLY,
                selected_evidence_ids=("S1",),
            ),
        )
    )
    bad = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Price is 999 EUR.",
                evidence_refs=("S1",),
            ),
        ),
    )
    result = validate_structured_answer(
        bad,
        analysis=analysis,
        assessment=assessment,
        labels=labels,
        generation_id=generation,
    )
    assert result.ok is False

    good_labels = assign_labels(packed)
    good = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Team annual is USD 240.",
                evidence_refs=("S1",),
                claim_type="numeric",
            ),
        ),
    )
    ok = validate_structured_answer(
        good,
        analysis=analysis,
        assessment=default_supports_assessment(analysis, packed),
        labels=good_labels,
        generation_id=generation,
    )
    assert ok.ok is True
    assert ok.grounded is True
    assert grounded_allowed(AnswerStatus.ABSTAINED, has_claims=False) is False


@pytest.mark.asyncio
async def test_stub_llm_routes_assessment_answer_verify() -> None:
    """Stub provider returns assessment, answer, and empty verifier fixtures."""
    llm = StubLlmProvider()
    analysis = await llm.parse(
        model="x",
        prompt="User question:\nWhat is Team annual of 240?",
        schema=QueryAnalysis,
        reasoning_effort="none",
        max_output_tokens=100,
    )
    assert analysis.parts
    assessment = await llm.parse(
        model="x",
        prompt='Candidates:\nS1|chunk|doc#a|Team 240\nQuery plan:\n{"part_id":"p1"}',
        schema=EvidenceAssessment,
        reasoning_effort="low",
        max_output_tokens=100,
    )
    assert assessment.parts[0].selected_evidence_ids
    answer = await llm.parse(
        model="x",
        prompt="Evidence labels:\nS1|support=supports|doc#a|Team annual is USD 240.",
        schema=StructuredAnswer,
        reasoning_effort="low",
        max_output_tokens=100,
    )
    assert answer.claims[0].evidence_refs == ("S1",)
    from app.services.answer_schemas import VerifierResult

    verified = await llm.parse(
        model="x",
        prompt="verify",
        schema=VerifierResult,
        reasoning_effort="medium",
        max_output_tokens=100,
    )
    assert verified.issues == ()
    assert should_verify(analysis, answer) is True


@pytest.mark.asyncio
async def test_repair_rejects_new_evidence_ids() -> None:
    """Repair cannot introduce evidence labels outside the allowlist."""
    from app.services.verification import VerificationService

    class _BadRepair(StubLlmProvider):
        """Return a repaired answer that invents an unknown evidence label."""

        async def parse(self, **kwargs):  # type: ignore[no-untyped-def]
            """Override structured answer responses with an illegal citation."""
            if kwargs["schema"] is StructuredAnswer:
                return StructuredAnswer(
                    proposed_status=AnswerStatus.ANSWERED,
                    claims=(
                        AnswerClaim(
                            claim_id="c1",
                            part_id="p1",
                            text="x",
                            evidence_refs=("S99",),
                        ),
                    ),
                )
            return await super().parse(**kwargs)

    service = VerificationService(_BadRepair(), model="x")
    with pytest.raises(IndexValidationError, match=VALIDATION_NEW_EVIDENCE):
        await service.repair(
            _analysis(),
            StructuredAnswer(proposed_status=AnswerStatus.ABSTAINED, unanswered_part_ids=("p1",)),
            labels=(),
            issues=("validation_claim_invalid",),
            allowed_refs=frozenset({"S1"}),
        )
