"""Recompute part coverage from final validated claims after strip/repair."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from app.domain.enums import AnswerStatus
from app.services.answer_schemas import AnswerClaim, StructuredAnswer
from app.services.evidence import effectively_covering
from app.services.evidence_schemas import (
    EvidenceAssessment,
    EvidenceLabel,
    EvidenceSupport,
)
from app.understanding.schemas import QueryAnalysis
from app.validation.derivation_permission import B1PublicationPlan


def covered_part_ids(
    analysis: QueryAnalysis,
    answer: StructuredAnswer,
    assessment: EvidenceAssessment,
) -> tuple[str, ...]:
    """Return analysis parts covered by nonempty claims assigned to that part.

    Knowledge parts require effective covering support plus a nonempty claim.
    Parts covered solely by conversation-kind claims do not require S support.
    """
    claims_by_part: dict[str, list[AnswerClaim]] = {}
    for claim in answer.claims:
        if not claim.text.strip():
            continue
        claims_by_part.setdefault(claim.part_id, []).append(claim)

    assessed_by_id = {part.part_id: part for part in assessment.parts}
    covered: list[str] = []
    for part in analysis.parts:
        part_claims = claims_by_part.get(part.part_id)
        if not part_claims:
            continue
        if all(claim.evidence_kind == "conversation" for claim in part_claims):
            covered.append(part.part_id)
            continue
        assessed = assessed_by_id.get(part.part_id)
        if assessed is not None and effectively_covering(assessed):
            covered.append(part.part_id)
    return tuple(covered)


def unanswered_from_claims(
    analysis: QueryAnalysis,
    answer: StructuredAnswer,
    assessment: EvidenceAssessment,
) -> tuple[str, ...]:
    """Mandatory analysis parts not covered by final validated claim assignment."""
    covered = set(covered_part_ids(analysis, answer, assessment))
    return tuple(part.part_id for part in analysis.parts if part.part_id not in covered)


def knowledge_publishable_part_ids(
    publication: B1PublicationPlan,
    assessment: EvidenceAssessment,
) -> frozenset[str]:
    """Parts eligible for knowledge claims under the active publication owner.

    Under B1, reuse the plan's S/conflict publishable sets. When B1 is inactive,
    fall back to assessment covering support with selected evidence - same support
    gate coverage already uses (no parallel policy).
    """
    if publication.b1_active:
        return publication.normal_publishable_part_ids | publication.conflict_publishable_part_ids
    return frozenset(
        part.part_id
        for part in assessment.parts
        if effectively_covering(part) and part.selected_evidence_ids
    )


def completeness_target_part_ids(
    analysis: QueryAnalysis,
    publication: B1PublicationPlan,
    assessment: EvidenceAssessment,
    *,
    user_history_available: bool,
) -> frozenset[str]:
    """Parts that completeness repair may try to fill before honest PARTIAL.

    Union of knowledge-publishable parts with conversation-eligible parts when USER
    history is packed. Reuses B1 allowlists when active; otherwise mirrors B1's
    conversation candidacy rules without a parallel policy owner.
    """
    from app.understanding.schemas import PartAnswerMode, SourceMode

    targets = set(knowledge_publishable_part_ids(publication, assessment))
    if not user_history_available:
        return frozenset(targets)
    if publication.b1_active:
        targets |= set(publication.allowed_part_ids)
        return frozenset(targets)
    if analysis.source_mode is SourceMode.CONVERSATION:
        targets |= {part.part_id for part in analysis.parts}
    else:
        targets |= {
            part.part_id
            for part in analysis.parts
            if part.answer_mode is PartAnswerMode.VERIFY_PREMISE
        }
    return frozenset(targets)


def uncovered_publishable_part_ids(
    analysis: QueryAnalysis,
    answer: StructuredAnswer,
    assessment: EvidenceAssessment,
    *,
    publishable_part_ids: frozenset[str],
) -> tuple[str, ...]:
    """Return knowledge-publishable parts that still lack covering claims.

    Completeness signal owned by the coverage layer: B1/publication decides which
    parts were publishable; this helper only reports omit-vs-allowlist gaps.
    Does not invent claims or weaken fail-closed status math.
    """
    if not publishable_part_ids:
        return ()
    covered = set(covered_part_ids(analysis, answer, assessment))
    return tuple(
        part.part_id
        for part in analysis.parts
        if part.part_id in publishable_part_ids and part.part_id not in covered
    )


def _absence_only_claims(claims: Sequence[AnswerClaim]) -> bool:
    """True when every nonempty claim is an attested-absence explanation."""
    return bool(claims) and all(claim.claim_type == "absence" for claim in claims)


def _label_map(
    labels: Mapping[str, EvidenceLabel] | Sequence[EvidenceLabel] | None,
) -> Mapping[str, EvidenceLabel]:
    """Normalize optional label input to a label-id map."""
    if labels is None:
        return {}
    if isinstance(labels, Mapping):
        return labels
    return {label.label: label for label in labels}


def _claim_has_effective_supports(
    claim: AnswerClaim,
    *,
    support_by_part: Mapping[str, EvidenceSupport],
    labels: Mapping[str, EvidenceLabel],
) -> bool:
    """True when a knowledge claim is backed by SUPPORTS (part or cited label)."""
    if claim.evidence_kind == "conversation":
        return False
    part_support = support_by_part.get(claim.part_id)
    if part_support is EvidenceSupport.SUPPORTS:
        return True
    if part_support is EvidenceSupport.ABSENCE_ATTESTED:
        return False
    for ref in claim.evidence_refs:
        label = labels.get(ref)
        if label is not None and label.support is EvidenceSupport.SUPPORTS:
            return True
    return False


def _absence_attested_covering(
    analysis: QueryAnalysis,
    assessment: EvidenceAssessment,
    claims: Sequence[AnswerClaim],
    unanswered: Sequence[str],
    *,
    labels: Mapping[str, EvidenceLabel],
) -> bool:
    """True when full coverage is absence-attested with no SUPPORTS-backed claims.

    Mirrors resolve_business_status: covered knowledge parts are all
    ABSENCE_ATTESTED. Survives model claim_type mislabels (fact/other) when
    assessment support is absence-only.
    """
    if unanswered or not claims or not analysis.parts:
        return False
    support_by_part = {part.part_id: part.support for part in assessment.parts}
    covered = [
        part
        for part in assessment.parts
        if part.part_id not in set(unanswered)
        and part.support
        in {EvidenceSupport.SUPPORTS, EvidenceSupport.ABSENCE_ATTESTED}
    ]
    if not covered or not all(
        part.support is EvidenceSupport.ABSENCE_ATTESTED for part in covered
    ):
        return False
    return not any(
        _claim_has_effective_supports(
            claim, support_by_part=support_by_part, labels=labels
        )
        for claim in claims
    )


def _normalize_absence_claims(
    claims: Sequence[AnswerClaim],
) -> tuple[AnswerClaim, ...]:
    """Force claim_type=absence so grounded/status invariants stay consistent."""
    normalized: list[AnswerClaim] = []
    for claim in claims:
        if claim.claim_type == "absence":
            normalized.append(claim)
        else:
            normalized.append(claim.model_copy(update={"claim_type": "absence"}))
    return tuple(normalized)


def coerce_claims_for_absence_attested(
    answer: StructuredAnswer,
    assessment: EvidenceAssessment,
) -> StructuredAnswer:
    """Set claim_type=absence when the part assessment is ABSENCE_ATTESTED.

    Schema default for claim_type is fact; coerce before deterministic validation
    when the part is already absence_attested so the answer is not rejected or
    published as a false-positive fact answer.
    """
    support_by_part = {part.part_id: part.support for part in assessment.parts}
    changed = False
    coerced: list[AnswerClaim] = []
    for claim in answer.claims:
        if (
            claim.evidence_kind == "knowledge"
            and claim.claim_type != "absence"
            and support_by_part.get(claim.part_id) is EvidenceSupport.ABSENCE_ATTESTED
        ):
            coerced.append(claim.model_copy(update={"claim_type": "absence"}))
            changed = True
        else:
            coerced.append(claim)
    if not changed:
        return answer
    return answer.model_copy(update={"claims": tuple(coerced)})


def align_documented_absence_publication(
    answer: StructuredAnswer,
    assessment: EvidenceAssessment,
) -> tuple[StructuredAnswer, EvidenceAssessment]:
    """Remap SUPPORTS → ABSENCE_ATTESTED for parts that already have claim_type=absence.

    Typed only: does not infer absence from claim wording.
    """
    absence_part_ids = {
        claim.part_id
        for claim in answer.claims
        if claim.evidence_kind == "knowledge"
        and claim.text.strip()
        and claim.claim_type == "absence"
    }
    if not absence_part_ids:
        return answer, assessment

    parts: list = []
    assessment_changed = False
    for part in assessment.parts:
        if part.part_id in absence_part_ids and part.support is EvidenceSupport.SUPPORTS:
            parts.append(
                part.model_copy(update={"support": EvidenceSupport.ABSENCE_ATTESTED})
            )
            assessment_changed = True
        else:
            parts.append(part)

    if not assessment_changed:
        return answer, assessment
    return answer, assessment.model_copy(update={"parts": tuple(parts)})


def recompute_claim_coverage(
    analysis: QueryAnalysis,
    answer: StructuredAnswer,
    assessment: EvidenceAssessment,
    labels: Mapping[str, EvidenceLabel] | Sequence[EvidenceLabel] | None = None,
) -> StructuredAnswer:
    """Reconcile proposed_status and unanswered_part_ids with final claims.

    Call only after strip/repair and successful full validation. Does not
    override conflict, clarification, or interaction. Does not inspect global
    numeral unions or force fixed numeral counts per part.

    Absence-attested covering (and absence-only claim_type sets) publish as
    ABSTAINED with claims retained; fact coverage still maps to ANSWERED / PARTIAL.
    """
    label_lookup = _label_map(labels)
    status = answer.proposed_status
    if status in {
        AnswerStatus.CONFLICT,
        AnswerStatus.CLARIFICATION,
        AnswerStatus.INTERACTION,
        AnswerStatus.ERROR,
    }:
        return answer

    unanswered = unanswered_from_claims(analysis, answer, assessment)
    claims = tuple(claim for claim in answer.claims if claim.text.strip())
    if not claims or not analysis.parts or len(unanswered) == len(analysis.parts):
        next_status = AnswerStatus.ABSTAINED
        if not analysis.parts:
            unanswered = ()
        else:
            unanswered = tuple(part.part_id for part in analysis.parts)
        claims = ()
    elif unanswered:
        next_status = AnswerStatus.PARTIAL
    elif _absence_attested_covering(
        analysis, assessment, claims, unanswered, labels=label_lookup
    ) or _absence_only_claims(claims):
        next_status = AnswerStatus.ABSTAINED
        claims = _normalize_absence_claims(claims)
    else:
        next_status = AnswerStatus.ANSWERED

    if (
        answer.proposed_status is next_status
        and answer.unanswered_part_ids == unanswered
        and answer.claims == claims
    ):
        return answer
    return answer.model_copy(
        update={
            "proposed_status": next_status,
            "unanswered_part_ids": unanswered,
            "claims": claims,
        }
    )


# Backwards-compatible name used by ask_pipeline and older tests.
apply_hypothesis_coverage = recompute_claim_coverage
