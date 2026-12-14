"""Neutral tests for absence attestation, H-cite policy, and support projection."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from app.conversation.memory import HistoryLabel
from app.domain.enums import AnswerStatus, MessageRole
from app.services.answer_schemas import AnswerClaim, StructuredAnswer
from app.services.evidence import project_assessment_support
from app.services.evidence_schemas import (
    EvidenceAssessment,
    EvidenceLabel,
    EvidenceSupport,
    PartAssessment,
)
from app.texts.answering import (
    VALIDATION_ABSENCE_UNATTESTED,
    VALIDATION_EVIDENCE_KIND_INVALID,
    VALIDATION_MISSING_CONDITION_GAP,
    VALIDATION_RELATED_ONLY,
)
from app.understanding.schemas import (
    PartAnswerMode,
    QueryAnalysis,
    QueryPart,
    SearchQuery,
    SourceMode,
)
from app.validation.claims import check_claim_evidence_kinds, check_claims
from app.validation.hypothesis_coverage import covered_part_ids
from app.validation.pipeline import validate_structured_answer
from app.validation.statuses import coverage_unanswered, resolve_business_status


def _analysis(*part_ids: str) -> QueryAnalysis:
    """Build a knowledge analysis with documented_lookup parts."""
    parts = tuple(
        QueryPart(
            part_id=part_id,
            text=f"lookup {part_id}",
            answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
            search_queries=(SearchQuery(text=f"lookup {part_id}", language="en"),),
        )
        for part_id in part_ids
    )
    return QueryAnalysis(
        resolved_question="lookup",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        parts=parts,
    )


def _label(
    *,
    label: str = "S1",
    support: EvidenceSupport = EvidenceSupport.SUPPORTS,
    excerpt: str = "Widget Alpha list amount is 55 units.",
    chunk_id: UUID | None = None,
) -> EvidenceLabel:
    """Build one S-label with neutral synthetic excerpt."""
    return EvidenceLabel(
        label=label,
        chunk_id=chunk_id or uuid4(),
        generation_id=uuid4(),
        document_id="widget-alpha",
        document_version="1.0",
        section_anchor="amounts",
        start_offset=0,
        end_offset=max(1, len(excerpt)),
        content_hash="b" * 64,
        excerpt=excerpt,
        url="/v1/sources/widget-alpha",
        support=support,
    )


def _history(
    *,
    label: str,
    role: MessageRole,
    excerpt: str,
) -> HistoryLabel:
    """Build one history label with a typed role."""
    return HistoryLabel(
        label=label,
        message_id=uuid4(),
        turn_id=uuid4(),
        role=role.value,
        sequence=1,
        excerpt=excerpt,
    )


def test_supported_fact_answered_coverage() -> None:
    """Supported knowledge claim covers the part."""
    analysis = _analysis("p1")
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=("S1",),
            ),
        )
    )
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Widget Alpha list amount is 55 units.",
                evidence_refs=("S1",),
                claim_type="numeric",
            ),
        ),
    )
    assert covered_part_ids(analysis, answer, assessment) == ("p1",)
    assert resolve_business_status(analysis, assessment) is AnswerStatus.ANSWERED


def test_omitted_fact_related_only_abstains() -> None:
    """Pack omission marked related_only does not cover the part."""
    analysis = _analysis("p1")
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.RELATED_ONLY,
                selected_evidence_ids=("S1",),
            ),
        )
    )
    assert coverage_unanswered(analysis, assessment) == ("p1",)
    assert resolve_business_status(analysis, assessment) is AnswerStatus.ABSTAINED


def test_absence_attested_covers_absence_claim() -> None:
    """Explicit absence_attested support may cover an absence claim."""
    analysis = _analysis("p1")
    label = _label(
        support=EvidenceSupport.ABSENCE_ATTESTED,
        excerpt="Widget Alpha monthly amount is unpublished in this edition.",
    )
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.ABSENCE_ATTESTED,
                selected_evidence_ids=("S1",),
            ),
        )
    )
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Widget Alpha monthly amount is unpublished in this edition.",
                evidence_refs=("S1",),
                claim_type="absence",
            ),
        ),
    )
    issues = check_claims(answer, analysis, {"S1": label}, assessment=assessment)
    assert VALIDATION_ABSENCE_UNATTESTED not in issues
    assert covered_part_ids(analysis, answer, assessment) == ("p1",)


def test_absence_only_coverage_remaps_to_abstained() -> None:
    """Full coverage by absence-only claims publishes as abstained, claims retained."""
    from app.validation.hypothesis_coverage import recompute_claim_coverage
    from app.validation.statuses import check_status_invariants, grounded_allowed

    analysis = _analysis("p1")
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.ABSENCE_ATTESTED,
                selected_evidence_ids=("S1",),
            ),
        )
    )
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Widget Alpha monthly amount is unpublished in this edition.",
                evidence_refs=("S1",),
                claim_type="absence",
            ),
        ),
    )
    remapped = recompute_claim_coverage(analysis, answer, assessment)
    assert remapped.proposed_status is AnswerStatus.ABSTAINED
    assert remapped.claims and remapped.claims[0].claim_type == "absence"
    assert remapped.unanswered_part_ids == ()
    assert check_status_invariants(remapped, analysis, assessment) == []
    assert grounded_allowed(
        remapped.proposed_status,
        has_claims=True,
        claims=remapped.claims,
    )
    assert resolve_business_status(analysis, assessment) is AnswerStatus.ABSTAINED


def test_supports_with_typed_absence_claim_remaps_to_absence_attested() -> None:
    """Typed absence claims under SUPPORTS remapped to ABSENCE_ATTESTED → abstained."""
    from app.validation.hypothesis_coverage import (
        align_documented_absence_publication,
        recompute_claim_coverage,
    )
    from app.validation.statuses import check_status_invariants, grounded_allowed

    analysis = _analysis("p1")
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=("S1",),
            ),
        )
    )
    label = _label(
        support=EvidenceSupport.SUPPORTS,
        excerpt="This page does not publish a quantified uptime commitment.",
    )
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="FlowDesk does not publish a quantified uptime commitment.",
                evidence_refs=("S1",),
                claim_type="absence",
            ),
        ),
    )
    aligned_answer, aligned_assessment = align_documented_absence_publication(answer, assessment)
    assert aligned_answer.claims[0].claim_type == "absence"
    assert aligned_assessment.parts[0].support is EvidenceSupport.ABSENCE_ATTESTED
    remapped = recompute_claim_coverage(analysis, aligned_answer, aligned_assessment, {"S1": label})
    assert remapped.proposed_status is AnswerStatus.ABSTAINED
    assert remapped.claims and remapped.claims[0].claim_type == "absence"
    assert check_status_invariants(remapped, analysis, aligned_assessment) == []
    assert grounded_allowed(
        remapped.proposed_status,
        has_claims=True,
        claims=remapped.claims,
    )


def test_align_does_not_infer_absence_from_fact_wording() -> None:
    """Fact claims are not remapped by wording; SUPPORTS stays SUPPORTS."""
    from app.validation.hypothesis_coverage import align_documented_absence_publication

    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=("S1",),
            ),
        )
    )
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="FlowDesk does not publish a quantified uptime commitment.",
                evidence_refs=("S1",),
                claim_type="fact",
            ),
        ),
    )
    aligned_answer, aligned_assessment = align_documented_absence_publication(answer, assessment)
    assert aligned_answer.claims[0].claim_type == "fact"
    assert aligned_assessment.parts[0].support is EvidenceSupport.SUPPORTS


def test_absence_attested_remaps_mislabeled_fact_claim_type() -> None:
    """ABSENCE_ATTESTED covering remaps even when the model left claim_type=fact."""
    from app.validation.hypothesis_coverage import (
        coerce_claims_for_absence_attested,
        recompute_claim_coverage,
    )
    from app.validation.statuses import check_status_invariants, grounded_allowed

    analysis = _analysis("p1")
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.ABSENCE_ATTESTED,
                selected_evidence_ids=("S1",),
            ),
        )
    )
    label = _label(
        support=EvidenceSupport.ABSENCE_ATTESTED,
        excerpt="Widget Alpha monthly amount is unpublished in this edition.",
    )
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Widget Alpha monthly amount is unpublished in this edition.",
                evidence_refs=("S1",),
                claim_type="fact",
            ),
        ),
    )
    coerced = coerce_claims_for_absence_attested(answer, assessment)
    assert coerced.claims[0].claim_type == "absence"
    remapped = recompute_claim_coverage(analysis, answer, assessment, {"S1": label})
    assert remapped.proposed_status is AnswerStatus.ABSTAINED
    assert remapped.claims and remapped.claims[0].claim_type == "absence"
    assert remapped.unanswered_part_ids == ()
    assert check_status_invariants(remapped, analysis, assessment) == []
    assert grounded_allowed(
        remapped.proposed_status,
        has_claims=True,
        claims=remapped.claims,
    )


def test_absence_claim_without_attestation_rejected() -> None:
    """Absence claim citing only supports/related_only fails validation."""
    analysis = _analysis("p1")
    label = _label(support=EvidenceSupport.SUPPORTS)
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=("S1",),
            ),
        )
    )
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Widget Alpha monthly amount is unpublished.",
                evidence_refs=("S1",),
                claim_type="absence",
            ),
        ),
    )
    issues = check_claims(answer, analysis, {"S1": label}, assessment=assessment)
    assert VALIDATION_ABSENCE_UNATTESTED in issues


def test_non_absence_cannot_rely_only_on_absence_attested() -> None:
    """Ordinary claims may not cite only absence_attested labels."""
    analysis = _analysis("p1")
    label = _label(
        support=EvidenceSupport.ABSENCE_ATTESTED,
        excerpt="Widget Alpha monthly amount is unpublished in this edition.",
    )
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.ABSENCE_ATTESTED,
                selected_evidence_ids=("S1",),
            ),
        )
    )
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Widget Alpha monthly amount is unpublished in this edition.",
                evidence_refs=("S1",),
                claim_type="fact",
            ),
        ),
    )
    issues = check_claims(answer, analysis, {"S1": label}, assessment=assessment)
    assert VALIDATION_ABSENCE_UNATTESTED in issues


def test_missing_conditions_block_answered_claims() -> None:
    """Typed missing_conditions without absence attestation reject claimed parts."""
    analysis = _analysis("p1")
    label = _label()
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=("S1",),
                missing_conditions=("requested monthly amount absent from pack",),
            ),
        )
    )
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Widget Alpha list amount is 55 units.",
                evidence_refs=("S1",),
                claim_type="numeric",
            ),
        ),
    )
    issues = check_claims(answer, analysis, {"S1": label}, assessment=assessment)
    assert VALIDATION_MISSING_CONDITION_GAP in issues


def test_missing_conditions_allow_conversation_only_coverage() -> None:
    """S-pack gaps do not reject parts covered solely by USER conversation claims."""
    analysis = _analysis("p1")
    label = _label()
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.RELATED_ONLY,
                selected_evidence_ids=("S1",),
                missing_conditions=("requested selection absent from pack",),
            ),
        )
    )
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="The user selected Cobalt weekly.",
                evidence_refs=("H1",),
                claim_type="fact",
                evidence_kind="conversation",
            ),
        ),
    )
    issues = check_claims(answer, analysis, {"S1": label}, assessment=assessment)
    assert VALIDATION_MISSING_CONDITION_GAP not in issues


def test_related_only_only_claim_rejected() -> None:
    """Claims citing only related_only evidence remain invalid."""
    analysis = _analysis("p1")
    label = _label(support=EvidenceSupport.RELATED_ONLY)
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.RELATED_ONLY,
                selected_evidence_ids=("S1",),
            ),
        )
    )
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Widget Alpha list amount is 55 units.",
                evidence_refs=("S1",),
            ),
        ),
    )
    issues = check_claims(answer, analysis, {"S1": label}, assessment=assessment)
    assert VALIDATION_RELATED_ONLY in issues


def test_fail_closed_gap_support_downgrades_supports() -> None:
    """SUPPORTS plus missing_conditions fails closed to RELATED_ONLY."""
    from app.services.evidence import fail_closed_gap_support

    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=("S1",),
                missing_conditions=("requested monthly amount absent from pack",),
            ),
        )
    )
    fixed = fail_closed_gap_support(assessment)
    assert fixed.parts[0].support is EvidenceSupport.RELATED_ONLY
    assert fixed.parts[0].need_recovery is True
    assert fixed.need_recovery is True
    assert fixed.parts[0].missing_conditions == ("requested monthly amount absent from pack",)


def test_effectively_covering_rejects_supports_with_missing_conditions() -> None:
    """SUPPORTS+gap is not effectively covering; ABSENCE_ATTESTED with gap still is."""
    from app.services.evidence import effectively_covering

    supports_gap = PartAssessment(
        part_id="p1",
        support=EvidenceSupport.SUPPORTS,
        selected_evidence_ids=("S1",),
        missing_conditions=("sibling figure only",),
    )
    supports_ok = PartAssessment(
        part_id="p2",
        support=EvidenceSupport.SUPPORTS,
        selected_evidence_ids=("S1",),
    )
    absence_gap = PartAssessment(
        part_id="p3",
        support=EvidenceSupport.ABSENCE_ATTESTED,
        selected_evidence_ids=("S2",),
        missing_conditions=("document attests absence of X",),
    )
    related = PartAssessment(
        part_id="p4",
        support=EvidenceSupport.RELATED_ONLY,
        selected_evidence_ids=("S1",),
    )
    assert effectively_covering(supports_gap) is False
    assert effectively_covering(supports_ok) is True
    assert effectively_covering(absence_gap) is True
    assert effectively_covering(related) is False


def test_force_pack_recovery_single_part_lookup_gap() -> None:
    """Nonempty pack + single-part SUPPORTS gap forces recovery; VP-only does not."""
    from app.services.evidence import (
        fail_closed_gap_support,
        force_pack_recovery,
        skip_conversation_only_recovery,
    )

    lookup = _analysis("price")
    gap_assessment = fail_closed_gap_support(
        EvidenceAssessment(
            parts=(
                PartAssessment(
                    part_id="price",
                    support=EvidenceSupport.SUPPORTS,
                    selected_evidence_ids=("S1",),
                    missing_conditions=("annual figure only",),
                    need_recovery=False,
                ),
            ),
            need_recovery=False,
        )
    )
    assert force_pack_recovery(lookup, gap_assessment, pack_nonempty=True) is True
    assert skip_conversation_only_recovery(lookup, gap_assessment, pack_nonempty=True) is False

    mixed = QueryAnalysis(
        resolved_question="mixed",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        parts=(
            QueryPart(
                part_id="pref",
                text="preference",
                answer_mode=PartAnswerMode.VERIFY_PREMISE,
                search_queries=(SearchQuery(text="preference", language="en"),),
            ),
            QueryPart(
                part_id="price",
                text="price",
                answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                search_queries=(SearchQuery(text="price", language="en"),),
            ),
        ),
    )
    lookups_ok = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="pref",
                support=EvidenceSupport.RELATED_ONLY,
                selected_evidence_ids=(),
                need_recovery=True,
            ),
            PartAssessment(
                part_id="price",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=("S1",),
                need_recovery=False,
            ),
        ),
        need_recovery=True,
    )
    assert force_pack_recovery(mixed, lookups_ok, pack_nonempty=True) is False
    assert skip_conversation_only_recovery(mixed, lookups_ok, pack_nonempty=True) is True


def test_coverage_unanswered_treats_supports_gap_as_uncovered() -> None:
    """coverage_unanswered uses effectively_covering, not bare SUPPORTS enum."""
    analysis = _analysis("p1")
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=("S1",),
                missing_conditions=("requested monthly amount absent from pack",),
            ),
        )
    )
    assert coverage_unanswered(analysis, assessment) == ("p1",)
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Annual list amount is 240 units.",
                evidence_refs=("S1",),
            ),
        ),
    )
    assert covered_part_ids(analysis, answer, assessment) == ()


def test_projection_disagreement_becomes_related_only() -> None:
    """Disagreeing multi-part dispositions merge to related_only, not last-write-wins."""
    chunk = uuid4()
    gen = uuid4()
    labels = (
        EvidenceLabel(
            label="S1",
            chunk_id=chunk,
            generation_id=gen,
            document_id="widget-alpha",
            document_version="1.0",
            section_anchor="a",
            start_offset=0,
            end_offset=10,
            content_hash="c" * 64,
            excerpt="shared excerpt",
            url="/v1/sources/widget-alpha",
            support=EvidenceSupport.SUPPORTS,
        ),
    )
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=("S1",),
            ),
            PartAssessment(
                part_id="p2",
                support=EvidenceSupport.ABSENCE_ATTESTED,
                selected_evidence_ids=("S1",),
            ),
        )
    )
    projected = project_assessment_support(labels, assessment)
    assert projected[0].support is EvidenceSupport.RELATED_ONLY


def test_user_history_conversation_claim_allowed() -> None:
    """USER history may ground conversation-kind claims."""
    history = {
        "H1": _history(
            label="H1",
            role=MessageRole.USER,
            excerpt="Use Cobalt tier on the weekly cycle.",
        )
    }
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="The user selected Cobalt tier on the weekly cycle.",
                evidence_refs=("H1",),
                evidence_kind="conversation",
            ),
        ),
    )
    issues = check_claim_evidence_kinds(answer, s_labels={}, history_labels=history)
    assert issues == []


def test_assistant_history_never_evidence() -> None:
    """ASSISTANT history cannot ground any claim."""
    history = {
        "H2": _history(
            label="H2",
            role=MessageRole.ASSISTANT,
            excerpt="Cobalt tier costs 18 units.",
        )
    }
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Cobalt tier costs 18 units.",
                evidence_refs=("H2",),
                evidence_kind="conversation",
            ),
        ),
    )
    issues = check_claim_evidence_kinds(answer, s_labels={}, history_labels=history)
    assert VALIDATION_EVIDENCE_KIND_INVALID in issues


def test_knowledge_claim_cannot_use_only_history() -> None:
    """Knowledge-kind claims cannot cite H-labels."""
    history = {
        "H1": _history(
            label="H1",
            role=MessageRole.USER,
            excerpt="Widget Alpha list amount is 55 units.",
        )
    }
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Widget Alpha list amount is 55 units.",
                evidence_refs=("H1",),
                evidence_kind="knowledge",
            ),
        ),
    )
    issues = check_claim_evidence_kinds(answer, s_labels={}, history_labels=history)
    assert VALIDATION_EVIDENCE_KIND_INVALID in issues


def test_mixed_answer_per_claim_kinds() -> None:
    """Mixed answers validate conversation via USER H and knowledge via S."""
    analysis = _analysis("p1", "p2")
    label = _label(excerpt="Widget Alpha list amount is 55 units.")
    history = {
        "H1": _history(
            label="H1",
            role=MessageRole.USER,
            excerpt="Prefer Cobalt tier.",
        )
    }
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=("S1",),
            ),
            PartAssessment(
                part_id="p2",
                support=EvidenceSupport.IRRELEVANT,
                selected_evidence_ids=(),
            ),
        )
    )
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Widget Alpha list amount is 55 units.",
                evidence_refs=("S1",),
                claim_type="numeric",
                evidence_kind="knowledge",
            ),
            AnswerClaim(
                claim_id="c2",
                part_id="p2",
                text="The user prefers Cobalt tier.",
                evidence_refs=("H1",),
                evidence_kind="conversation",
            ),
        ),
        unanswered_part_ids=(),
    )
    result = validate_structured_answer(
        answer,
        analysis=analysis,
        assessment=assessment,
        labels=(label,),
        generation_id=label.generation_id,
        history_labels=tuple(history.values()),
    )
    assert result.ok
    assert set(covered_part_ids(analysis, answer, assessment)) == {"p1", "p2"}


def test_merge_verify_issues_forces_validation_not_ok() -> None:
    """Verifier issue codes fail-close a structurally-ok repair validation."""
    from app.services.ask_pipeline import (
        _merge_verify_issues,
        _validation_has_semantic_verifier_issues,
    )
    from app.services.verifier_codes import VerifierIssueCode
    from app.texts.answering import VALIDATION_CLAIM_INVALID
    from app.validation.pipeline import ValidationIssue, ValidationResult

    ok = ValidationResult(ok=True, issues=(), grounded=True)
    merged = _merge_verify_issues(ok, (VerifierIssueCode.UNSUPPORTED_CLAIM.value,))
    assert merged.ok is False
    assert merged.grounded is False
    assert VerifierIssueCode.UNSUPPORTED_CLAIM.value in {issue.code for issue in merged.issues}
    assert _merge_verify_issues(ok, ()).ok is True
    assert _validation_has_semantic_verifier_issues(merged) is True
    deterministic_only = ValidationResult(
        ok=False,
        issues=(ValidationIssue(code=VALIDATION_CLAIM_INVALID),),
        grounded=False,
    )
    assert _validation_has_semantic_verifier_issues(deterministic_only) is False


def test_sibling_supports_catalog_safe_status_abstains() -> None:
    """Related catalog framed as SUPPORTS must not publish answered via safe_status.

    Freeze-class path: assessor marks SUPPORTS without missing_conditions, repair
    revalidation may pass, then post-repair verify fails → _safe_status.
    """
    from app.services.ask_pipeline import _merge_verify_issues, _safe_status
    from app.services.verifier_codes import VerifierIssueCode
    from app.validation.pipeline import ValidationResult

    analysis = _analysis("p1")
    label = _label(
        excerpt="Published catalog tiers are Widget Free, Widget Team, and Widget Business."
    )
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=("S1",),
            ),
        )
    )
    sibling_answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text=(
                    "The available tiers listed are Widget Free, Widget Team, and Widget Business."
                ),
                evidence_refs=("S1",),
                claim_type="fact",
            ),
        ),
    )
    # Without the verify gate, SUPPORTS + claims resolve as answered coverage.
    assert resolve_business_status(analysis, assessment, labels={"S1": label}) is (
        AnswerStatus.ANSWERED
    )
    assert covered_part_ids(analysis, sibling_answer, assessment) == ("p1",)

    repair_ok = ValidationResult(ok=True, issues=(), grounded=True)
    gated = _merge_verify_issues(repair_ok, (VerifierIssueCode.UNSUPPORTED_CLAIM.value,))
    assert gated.ok is False
    safe = _safe_status(analysis, assessment, labels={"S1": label})
    assert safe.proposed_status is AnswerStatus.ABSTAINED
    assert safe.claims == ()


def test_honest_supports_stays_answered_without_verify_issues() -> None:
    """Attesting SUPPORTS coverage stays answered when the verify gate is clean."""
    from app.services.ask_pipeline import _merge_verify_issues
    from app.validation.pipeline import ValidationResult

    analysis = _analysis("p1")
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=("S1",),
            ),
        )
    )
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Widget Alpha list amount is 55 units.",
                evidence_refs=("S1",),
                claim_type="numeric",
            ),
        ),
    )
    assert resolve_business_status(analysis, assessment) is AnswerStatus.ANSWERED
    assert covered_part_ids(analysis, answer, assessment) == ("p1",)
    assert _merge_verify_issues(ValidationResult(ok=True, issues=(), grounded=True), ()).ok


@pytest.mark.asyncio
async def test_post_repair_verify_gate_rejects_unsupported_sibling() -> None:
    """Post-repair verify with unsupported_claim forces validation not-ok."""
    from app.observability.latency import LatencyRecorder
    from app.services.answer_schemas import VerifierIssue, VerifierResult
    from app.services.ask_pipeline import _post_repair_verify_gate
    from app.services.verifier_codes import VerifierIssueCode
    from app.validation.pipeline import ValidationResult

    class _UnsupportedVerify:
        """Verifier stub that always reports an unsupported sibling claim."""

        verifier_attempts = 1
        verifier_budget_recovery = False

        async def verify(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            """Return one unsupported_claim issue for the repaired sibling."""
            return VerifierResult(
                issues=(
                    VerifierIssue(
                        code=VerifierIssueCode.UNSUPPORTED_CLAIM.value,
                        claim_ids=("c1",),
                        message="sibling catalog does not answer the requested fact",
                    ),
                )
            )

    analysis = _analysis("p1")
    label = _label(
        excerpt="Published catalog tiers are Widget Free, Widget Team, and Widget Business."
    )
    sibling = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text=(
                    "The available tiers listed are Widget Free, Widget Team, and Widget Business."
                ),
                evidence_refs=("S1",),
                claim_type="fact",
            ),
        ),
    )
    notes: list[str] = []
    validation, codes, delta = await _post_repair_verify_gate(
        verifier=_UnsupportedVerify(),  # type: ignore[arg-type]
        analysis=analysis,
        structured=sibling,
        labels=(label,),
        history_labels=(),
        recorder=LatencyRecorder(),
        notes=notes,
        validation=ValidationResult(ok=True, issues=(), grounded=True),
    )
    assert validation.ok is False
    assert VerifierIssueCode.UNSUPPORTED_CLAIM.value in codes
    assert delta == 1
    assert "post_repair_verify_failed" in notes
    assert any(note.startswith("verify:unsupported_claim") for note in notes)
