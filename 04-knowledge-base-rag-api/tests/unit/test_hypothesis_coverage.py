"""Structural claim-to-part coverage after validation (no global numeral unions)."""

from __future__ import annotations

from typing import cast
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
    ConstraintKind,
    ConstraintMention,
    ConstraintUsageRole,
    PartAnswerMode,
    QueryAnalysis,
    QueryPart,
    RiskTag,
    SearchQuery,
    SourceMode,
)
from app.validation.hypothesis_coverage import (
    apply_hypothesis_coverage,
    covered_part_ids,
    recompute_claim_coverage,
    unanswered_from_claims,
)
from app.validation.numbers import check_numbers, strip_unattested_numerals


def _part(part_id: str, text: str = "part") -> QueryPart:
    """Build one analysis part."""
    return QueryPart(
        part_id=part_id,
        text=text,
        answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
        search_queries=(SearchQuery(text=text, language="en", role="english"),),
    )


def _analysis(
    *part_ids: str,
    hypothesis: str | None = "5",
    risk: tuple[str, ...] = ("numeric_or_unit_sensitive", "derived_calculation"),
) -> QueryAnalysis:
    """Build multi-part analysis with optional hypothesis constraint."""
    parts = tuple(_part(part_id) for part_id in (part_ids or ("p1",)))
    constraints: tuple[ConstraintMention, ...] = ()
    if hypothesis is not None:
        constraints = (
            ConstraintMention(
                constraint_id="c_premise",
                kind=ConstraintKind.HYPOTHESIS,
                usage_role=ConstraintUsageRole.FACT_TO_VERIFY,
                text=hypothesis,
                provenance="user_question",
            ),
        )
    typed_risk: tuple[RiskTag, ...] = cast(tuple[RiskTag, ...], risk)
    return QueryAnalysis(
        resolved_question="q",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        parts=parts,
        constraints=constraints,
        risk_tags=typed_risk,
    )


def _label(tag: str, excerpt: str) -> EvidenceLabel:
    """Build one evidence label."""
    return EvidenceLabel(
        label=tag,
        chunk_id=uuid4(),
        generation_id=uuid4(),
        document_id="widget-spec",
        document_version="1.0",
        section_anchor="limits",
        start_offset=0,
        end_offset=max(10, len(excerpt)),
        content_hash="a" * 64,
        excerpt=excerpt,
        url="https://example.test/widget",
        support=EvidenceSupport.SUPPORTS,
    )


def _claim(
    claim_id: str,
    part_id: str,
    text: str,
    *refs: str,
) -> AnswerClaim:
    """Build one claim assigned to a part."""
    return AnswerClaim(
        claim_id=claim_id,
        part_id=part_id,
        text=text,
        evidence_refs=refs,
    )


def _assessment(*supported: str, evidence: str = "S1") -> EvidenceAssessment:
    """Mark listed parts as SUPPORTS with shared evidence id."""
    return EvidenceAssessment(
        parts=tuple(
            PartAssessment(
                part_id=part_id,
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=(evidence,),
            )
            for part_id in supported
        )
    )


def test_split_claims_cover_both_parts() -> None:
    """One valid claim per SUPPORTS part covers both without pairing numerals."""
    analysis = _analysis("alpha", "beta", hypothesis="5")
    labels = {"S1": _label("S1", "Base limit is 7. Peak limit is 42.")}
    assessment = _assessment("alpha", "beta")
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.PARTIAL,
        claims=(
            _claim("c1", "alpha", "The base limit is 7.", "S1"),
            _claim("c2", "beta", "The peak limit is 42.", "S1"),
        ),
        unanswered_part_ids=("alpha", "beta"),
    )
    assert covered_part_ids(analysis, answer, assessment) == ("alpha", "beta")
    fixed = recompute_claim_coverage(analysis, answer, assessment, labels)
    assert fixed.proposed_status is AnswerStatus.ANSWERED
    assert fixed.unanswered_part_ids == ()


def test_two_parts_two_claims_answered() -> None:
    """Scenario 1: two mandatory parts + one claim each → answered."""
    analysis = _analysis("p1", "p2", hypothesis="3")
    labels = {"S1": _label("S1", "Primary is 11. Secondary is 17.")}
    assessment = _assessment("p1", "p2")
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            _claim("c1", "p1", "Primary is 11.", "S1"),
            _claim("c2", "p2", "Secondary is 17.", "S1"),
        ),
    )
    out = apply_hypothesis_coverage(analysis, answer, assessment, labels)
    assert out.proposed_status is AnswerStatus.ANSWERED
    assert out.unanswered_part_ids == ()


def test_only_first_part_covered_partial() -> None:
    """Scenario 2: first covered, second missing → partial."""
    analysis = _analysis("p1", "p2", hypothesis="3")
    labels = {"S1": _label("S1", "Primary is 11. Secondary is 17.")}
    assessment = _assessment("p1", "p2")
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(_claim("c1", "p1", "Primary is 11.", "S1"),),
    )
    out = recompute_claim_coverage(analysis, answer, assessment, labels)
    assert out.proposed_status is AnswerStatus.PARTIAL
    assert out.unanswered_part_ids == ("p2",)


def test_only_second_part_covered_partial() -> None:
    """Scenario 3: second covered, first missing → partial."""
    analysis = _analysis("p1", "p2", hypothesis="3")
    labels = {"S1": _label("S1", "Primary is 11. Secondary is 17.")}
    assessment = _assessment("p1", "p2")
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(_claim("c2", "p2", "Secondary is 17.", "S1"),),
    )
    out = recompute_claim_coverage(analysis, answer, assessment, labels)
    assert out.proposed_status is AnswerStatus.PARTIAL
    assert out.unanswered_part_ids == ("p1",)


def test_wrong_part_assignment_does_not_cover() -> None:
    """Scenario 4: claim assigned to the wrong part does not satisfy another."""
    analysis = _analysis("p1", "p2", hypothesis="3")
    labels = {"S1": _label("S1", "Primary is 11. Secondary is 17.")}
    assessment = _assessment("p1", "p2")
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            _claim("c1", "p2", "Primary is 11.", "S1"),
            _claim("c2", "p2", "Secondary is 17.", "S1"),
        ),
    )
    assert "p1" in unanswered_from_claims(analysis, answer, assessment)
    out = recompute_claim_coverage(analysis, answer, assessment, labels)
    assert out.proposed_status is AnswerStatus.PARTIAL
    assert out.unanswered_part_ids == ("p1",)


def test_extra_numeral_on_one_part_does_not_cover_other() -> None:
    """Scenario 5: unrelated attested numeral on p1 does not cover p2."""
    analysis = _analysis("p1", "p2", hypothesis="3")
    labels = {"S1": _label("S1", "Primary is 11. Secondary is 17. Extra is 99.")}
    assessment = _assessment("p1", "p2")
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(_claim("c1", "p1", "Primary is 11 and extra is 99.", "S1"),),
    )
    out = recompute_claim_coverage(analysis, answer, assessment, labels)
    assert out.unanswered_part_ids == ("p2",)
    assert out.proposed_status is AnswerStatus.PARTIAL


def test_strip_empty_claim_recomputes_coverage() -> None:
    """Scenario 6: stripping unsupported numerals drops claim; coverage updates."""
    analysis = _analysis("p1", "p2", hypothesis="3")
    labels = {"S1": _label("S1", "Primary is 11.")}
    assessment = _assessment("p1", "p2")
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            _claim("c1", "p1", "Primary is 11.", "S1"),
            _claim("c2", "p2", "Unsupported value is 3.", "S1"),
        ),
    )
    stripped = strip_unattested_numerals(answer, labels)
    # Premise digit 3 is unattested in S1 → whole claim dropped.
    assert all(claim.part_id != "p2" for claim in stripped.claims)
    out = recompute_claim_coverage(analysis, stripped, assessment, labels)
    assert out.proposed_status is AnswerStatus.PARTIAL
    assert out.unanswered_part_ids == ("p2",)


def test_repair_adding_missing_part_becomes_answered() -> None:
    """Scenario 7: after repair adds the missing part claim → answered."""
    analysis = _analysis("p1", "p2", hypothesis="3")
    labels = {"S1": _label("S1", "Primary is 11. Secondary is 17.")}
    assessment = _assessment("p1", "p2")
    before = StructuredAnswer(
        proposed_status=AnswerStatus.PARTIAL,
        claims=(_claim("c1", "p1", "Primary is 11.", "S1"),),
        unanswered_part_ids=("p2",),
    )
    repaired = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            _claim("c1", "p1", "Primary is 11.", "S1"),
            _claim("c2", "p2", "Secondary is 17.", "S1"),
        ),
        unanswered_part_ids=("p2",),  # stale pre-repair unanswered
    )
    out = recompute_claim_coverage(analysis, repaired, assessment, labels)
    assert out.proposed_status is AnswerStatus.ANSWERED
    assert out.unanswered_part_ids == ()
    # Stale unanswered discarded.
    assert before.unanswered_part_ids == ("p2",)


def test_ordinary_multipart_without_hypothesis() -> None:
    """Scenario 8: ordinary multi-part 1:1 mapping stays answered."""
    analysis = _analysis("p1", "p2", hypothesis=None, risk=())
    labels = {"S1": _label("S1", "Alpha is 8. Beta is 9.")}
    assessment = _assessment("p1", "p2")
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            _claim("c1", "p1", "Alpha is 8.", "S1"),
            _claim("c2", "p2", "Beta is 9.", "S1"),
        ),
    )
    out = recompute_claim_coverage(analysis, answer, assessment, labels)
    assert out.proposed_status is AnswerStatus.ANSWERED
    assert out.unanswered_part_ids == ()


def test_conflict_status_not_overridden() -> None:
    """Scenario 9: conflict remains conflict (hypothesis does not rewrite it)."""
    analysis = _analysis("p1", hypothesis="3")
    labels = {"S1": _label("S1", "Value is 11.")}
    assessment = _assessment("p1")
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.CONFLICT,
        claims=(_claim("c1", "p1", "Value is 11.", "S1"),),
        unanswered_part_ids=(),
    )
    out = recompute_claim_coverage(analysis, answer, assessment, labels)
    assert out is answer
    assert out.proposed_status is AnswerStatus.CONFLICT


def test_check_numbers_still_rejects_unattested() -> None:
    """Scenario 10: strict number validation unchanged."""
    labels = {"S1": _label("S1", "Documented value is 11.")}
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(_claim("c1", "p1", "Value is 3 and 11.", "S1"),),
    )
    assert check_numbers(answer, labels)
