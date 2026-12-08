"""False-premise correction: strict numbers, no conflict, repair routing."""

from __future__ import annotations

from uuid import uuid4

import pytest

from app.domain.enums import AnswerStatus
from app.services.answer_schemas import AnswerClaim, StructuredAnswer
from app.services.evidence_schemas import (
    EvidenceAssessment,
    EvidenceLabel,
    EvidenceSupport,
    PartAssessment,
)
from app.services.verification import VerificationService
from app.texts.answering import VALIDATION_NEW_EVIDENCE, VALIDATION_NUMBER_INVALID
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
from app.validation.numbers import check_numbers, strip_unattested_numerals, unattested_numerals
from app.validation.pipeline import ValidationIssue, validate_structured_answer
from app.validation.statuses import has_validated_conflict, resolve_business_status


def _part(part_id: str = "p1") -> QueryPart:
    """Build one analysis part."""
    return QueryPart(
        part_id=part_id,
        text=part_id,
        answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
        search_queries=(SearchQuery(text=part_id, language="en", role="english"),),
    )


def _analysis(
    *part_ids: str,
    hypothesis_numbers: tuple[str, ...] = (),
) -> QueryAnalysis:
    """Build analysis with optional hypothesis constraints."""
    parts = tuple(_part(part_id) for part_id in (part_ids or ("p1",)))
    constraints = tuple(
        ConstraintMention(
            constraint_id=f"c_hyp_{index}",
            kind=ConstraintKind.HYPOTHESIS,
            usage_role=ConstraintUsageRole.FACT_TO_VERIFY,
            text=number,
            provenance="user_question",
        )
        for index, number in enumerate(hypothesis_numbers, start=1)
    )
    return QueryAnalysis(
        resolved_question="q",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        parts=parts,
        constraints=constraints,
        risk_tags=("numeric_or_unit_sensitive",),
    )


def _label(tag: str, excerpt: str, *, document_id: str = "doc-a") -> EvidenceLabel:
    """Build one evidence label with excerpt text."""
    return EvidenceLabel(
        label=tag,
        chunk_id=uuid4(),
        generation_id=uuid4(),
        document_id=document_id,
        document_version="1.0",
        section_anchor="a",
        start_offset=0,
        end_offset=max(10, len(excerpt)),
        content_hash="a" * 64,
        excerpt=excerpt,
        url="https://example.test/doc",
        support=EvidenceSupport.SUPPORTS,
    )


def _claim(text: str, *refs: str, part_id: str = "p1") -> AnswerClaim:
    """Build one claim citing the given labels."""
    return AnswerClaim(
        claim_id="c1",
        part_id=part_id,
        text=text,
        evidence_refs=refs,
    )


def test_premise_and_evidence_co_mention_invalid() -> None:
    """Repeating unsupported premise next to evidence number stays invalid."""
    labels = {"S1": _label("S1", "The documented monthly price is USD 24.")}
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(_claim("The price changed from 18 to 24.", "S1"),),
    )
    assert VALIDATION_NUMBER_INVALID in check_numbers(answer, labels)


def test_old_vs_current_premise_mention_invalid() -> None:
    """Narrative that restates the unsupported premise numeral is invalid."""
    labels = {"S1": _label("S1", "Current list price is USD 24 per month.")}
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(_claim("18 is old or discounted; 24 is current.", "S1"),),
    )
    assert VALIDATION_NUMBER_INVALID in check_numbers(answer, labels)


def test_premise_derived_number_invalid() -> None:
    """Derived values computed from the premise are invalid without evidence."""
    labels = {"S1": _label("S1", "Annual payment is USD 240.")}
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(_claim("The annual total is 216.", "S1"),),
    )
    assert VALIDATION_NUMBER_INVALID in check_numbers(answer, labels)


def test_premise_only_numeric_claim_invalid() -> None:
    """A claim that only asserts the premise numeral is invalid."""
    labels = {"S1": _label("S1", "Monthly list price is USD 24.")}
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(_claim("The monthly price is 18.", "S1"),),
    )
    assert VALIDATION_NUMBER_INVALID in check_numbers(answer, labels)


def test_multiple_hypothesis_literals_not_freed_by_one_evidence_number() -> None:
    """One evidence-backed number does not validate other hypothesis digits."""
    labels = {"S1": _label("S1", "Value A is 24 units.")}
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(_claim("Values are 18 and 24 and also 9.", "S1"),),
    )
    assert VALIDATION_NUMBER_INVALID in check_numbers(answer, labels)


def test_evidence_backed_numbers_only_valid() -> None:
    """Claims using only attested numerals pass number validation."""
    labels = {
        "S1": _label("S1", "Monthly is USD 24 and annual is USD 240."),
    }
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            _claim(
                "That premise is not supported. Documented monthly is USD 24 "
                "and annual is USD 240.",
                "S1",
            ),
        ),
    )
    assert check_numbers(answer, labels) == []


def test_premise_digit_not_attested_by_longer_number_substring() -> None:
    """Claim '18' must not validate merely because evidence contains '180'."""
    labels = {"S1": _label("S1", "Administrative audit history is retained for 180 days.")}
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(_claim("The monthly premise of 18 is wrong; audit history is 180 days.", "S1"),),
    )
    assert VALIDATION_NUMBER_INVALID in check_numbers(answer, labels)


def test_strip_unattested_numerals_drops_mixed_claim_keeps_clean() -> None:
    """Any unattested numeral drops the whole claim; fully attested claims stay."""
    labels = {"S1": _label("S1", "Monthly is USD 24. Annual is USD 240.")}
    clean = _claim("Documented monthly is USD 24 and annual is USD 240.", "S1").model_copy(
        update={"claim_id": "c2"}
    )
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            _claim("Not 18; documented monthly is USD 24 and annual is USD 240.", "S1"),
            clean,
        ),
    )
    assert unattested_numerals(answer, labels) == [("c1", ("18",))]
    stripped = strip_unattested_numerals(answer, labels)
    assert len(stripped.claims) == 1
    assert stripped.claims[0].claim_id == "c2"
    assert "24" in stripped.claims[0].text
    assert "240" in stripped.claims[0].text
    assert check_numbers(stripped, labels) == []


def test_false_premise_never_creates_conflict_alone() -> None:
    """User hypothesis without validated multi-doc groups is not conflict."""
    analysis = _analysis("p1", hypothesis_numbers=("18",))
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=("S1",),
            ),
        )
    )
    labels = {"S1": _label("S1", "Monthly is USD 24.")}
    assert has_validated_conflict(assessment, labels) is False
    assert resolve_business_status(analysis, assessment, labels=labels) is AnswerStatus.ANSWERED


def test_full_support_correction_without_premise_digit_answered() -> None:
    """Evidence-only correction with full coverage resolves to answered."""
    analysis = _analysis("p1", hypothesis_numbers=("18",))
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=("S1",),
            ),
        )
    )
    labels = {"S1": _label("S1", "Monthly USD 24. Annual USD 240.")}
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            _claim(
                "The premise is unsupported. Documented monthly is USD 24 and annual is USD 240.",
                "S1",
            ),
        ),
    )
    generation_id = labels["S1"].generation_id
    # Align label generation for citation check.
    result = validate_structured_answer(
        answer,
        analysis=analysis,
        assessment=assessment,
        labels=tuple(labels.values()),
        generation_id=generation_id,
    )
    assert result.ok
    assert result.grounded
    assert resolve_business_status(analysis, assessment, labels=labels) is AnswerStatus.ANSWERED


def test_partial_and_zero_coverage_statuses() -> None:
    """Partial support maps to partial; no support maps to abstained."""
    analysis = _analysis("p1", "p2", hypothesis_numbers=("18",))
    partial = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=("S1",),
            ),
            PartAssessment(part_id="p2", support=EvidenceSupport.IRRELEVANT),
        )
    )
    zero = EvidenceAssessment(
        parts=(
            PartAssessment(part_id="p1", support=EvidenceSupport.IRRELEVANT),
            PartAssessment(part_id="p2", support=EvidenceSupport.RELATED_ONLY),
        )
    )
    assert resolve_business_status(analysis, partial) is AnswerStatus.PARTIAL
    assert resolve_business_status(analysis, zero) is AnswerStatus.ABSTAINED


@pytest.mark.asyncio
async def test_repair_rejects_new_evidence_ids() -> None:
    """Repair cannot invent labels outside the allowlist."""

    class _BadRepair:
        """Provider that returns an illegal evidence ref."""

        async def parse(self, **_kwargs):  # type: ignore[no-untyped-def]
            """Return a repaired answer citing an unknown label."""
            return StructuredAnswer(
                proposed_status=AnswerStatus.ANSWERED,
                claims=(_claim("Documented value is 24.", "S99"),),
            )

    service = VerificationService(_BadRepair(), model="x")  # type: ignore[arg-type]
    with pytest.raises(Exception) as excinfo:
        await service.repair(
            _analysis(),
            StructuredAnswer(
                proposed_status=AnswerStatus.ANSWERED,
                claims=(_claim("Value is 18.", "S1"),),
            ),
            labels=(_label("S1", "Value is 24."),),
            issues=(ValidationIssue(code=VALIDATION_NUMBER_INVALID),),
            allowed_refs=frozenset({"S1"}),
        )
    assert VALIDATION_NEW_EVIDENCE in str(excinfo.value)


def test_normalize_hypothesis_related_only_to_supports() -> None:
    """Selected evidence upgrades from related_only when a user hypothesis exists."""
    from app.services.evidence import normalize_hypothesis_assessment

    analysis = _analysis(hypothesis_numbers=("18",))
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.RELATED_ONLY,
                selected_evidence_ids=("S1",),
            ),
        )
    )
    normalized = normalize_hypothesis_assessment(analysis, assessment)
    assert normalized.parts[0].support is EvidenceSupport.SUPPORTS
    assert resolve_business_status(analysis, normalized) is AnswerStatus.ANSWERED


@pytest.mark.asyncio
async def test_one_repair_then_safe_fallback_path_notes() -> None:
    """Failed validation attempts one repair; persistent failure stays non-ok."""
    from app.services.ask_pipeline import _safe_status

    analysis = _analysis(hypothesis_numbers=("18",))
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=("S1",),
            ),
        )
    )
    labels = {"S1": _label("S1", "Monthly is USD 24. Annual is USD 240.")}
    bad = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(_claim("Annual total is 216 based on 18.", "S1"),),
    )
    first = validate_structured_answer(
        bad,
        analysis=analysis,
        assessment=assessment,
        labels=tuple(labels.values()),
        generation_id=labels["S1"].generation_id,
    )
    assert not first.ok
    assert any(issue.code == VALIDATION_NUMBER_INVALID for issue in first.issues)

    repaired = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            _claim(
                "The premise is unsupported. Documented monthly is USD 24 and annual is USD 240.",
                "S1",
            ),
        ),
    )
    second = validate_structured_answer(
        repaired,
        analysis=analysis,
        assessment=assessment,
        labels=tuple(labels.values()),
        generation_id=labels["S1"].generation_id,
    )
    assert second.ok

    still_bad = validate_structured_answer(
        bad,
        analysis=analysis,
        assessment=assessment,
        labels=tuple(labels.values()),
        generation_id=labels["S1"].generation_id,
    )
    safe = _safe_status(analysis, assessment, labels=labels)
    assert still_bad.ok is False
    assert safe.proposed_status is AnswerStatus.ABSTAINED
    assert safe.claims == ()


def test_grounded_compare_24_vs_79_dual_claims_pass() -> None:
    """Team 24 vs Business 79 passes when each numeral has attesting evidence."""
    labels = {
        "S1": _label("S1", "Team monthly payment is USD 24 per workspace."),
        "S2": _label("S2", "Business monthly payment is USD 79 per workspace."),
    }
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Team monthly is USD 24.",
                evidence_refs=("S1",),
            ),
            AnswerClaim(
                claim_id="c2",
                part_id="p1",
                text="Business monthly is USD 79.",
                evidence_refs=("S2",),
            ),
        ),
    )
    assert check_numbers(answer, labels) == []


def test_grounded_compare_single_claim_dual_evidence_pass() -> None:
    """A joint compare claim passes when cited excerpts attest every numeral."""
    labels = {
        "S1": _label("S1", "Team monthly payment is USD 24 per workspace."),
        "S2": _label("S2", "Business monthly payment is USD 79 per workspace."),
    }
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Team is USD 24 and Business is USD 79.",
                evidence_refs=("S1", "S2"),
            ),
        ),
    )
    assert check_numbers(answer, labels) == []


def test_unsupported_multi_number_compare_fail_closed() -> None:
    """Incomplete shared evidence for a multi-number claim stays invalid."""
    labels = {
        "S1": _label("S1", "Team monthly payment is USD 24 per workspace."),
    }
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Team is USD 24 and Business is USD 79.",
                evidence_refs=("S1",),
            ),
        ),
    )
    assert VALIDATION_NUMBER_INVALID in check_numbers(answer, labels)


def test_currency_binds_to_own_literal_not_first() -> None:
    """Currency tokens bind to their adjacent numeral, not always literals[0]."""
    labels = {
        "S1": _label("S1", "Team monthly is 24. Business monthly is USD 79."),
    }
    # USD appears only next to 79 in evidence; claim uses USD for both.
    # First numeral 24 is attested as a digit; USD for 24 is not in evidence,
    # but USD for 79 is - binding must use 79 for the second USD, not literals[0].
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Amounts are 24 and USD 79.",
                evidence_refs=("S1",),
            ),
        ),
    )
    assert check_numbers(answer, labels) == []
