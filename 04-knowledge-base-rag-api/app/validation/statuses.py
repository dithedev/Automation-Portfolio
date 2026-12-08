"""Enforce answer status invariants against coverage and conflicts."""

from collections.abc import Mapping, Sequence

from app.domain.enums import AnswerStatus
from app.services.answer_schemas import AnswerClaim, StructuredAnswer
from app.services.evidence_schemas import (
    EvidenceAssessment,
    EvidenceLabel,
    EvidenceSupport,
)
from app.texts.answering import VALIDATION_STATUS_INVALID
from app.understanding.schemas import QueryAnalysis, SourceMode


def _absence_only_claims(claims: Sequence[AnswerClaim]) -> bool:
    """True when every nonempty claim is claim_type=absence."""
    nonempty = tuple(claim for claim in claims if claim.text.strip())
    return bool(nonempty) and all(claim.claim_type == "absence" for claim in nonempty)


def grounded_allowed(
    status: AnswerStatus,
    *,
    has_claims: bool,
    claims: Sequence[AnswerClaim] | None = None,
) -> bool:
    """Return whether grounded=true is permitted for the published status.

    Empty abstain/clarify/interaction stay ungrounded. Attested absence-only
    abstains may be grounded when claims are present and all are ``absence``.
    """
    if status is AnswerStatus.ABSTAINED:
        if not has_claims or claims is None:
            return False
        return _absence_only_claims(claims)
    if status in {AnswerStatus.CLARIFICATION, AnswerStatus.INTERACTION}:
        return False
    if status is AnswerStatus.ERROR:
        return False
    return (
        status
        in {
            AnswerStatus.ANSWERED,
            AnswerStatus.PARTIAL,
            AnswerStatus.CONFLICT,
        }
        and has_claims
    )


def validated_conflict_groups(
    assessment: EvidenceAssessment,
    labels: Mapping[str, EvidenceLabel] | None = None,
) -> tuple[tuple[str, ...], ...]:
    """Return conflict groups that meet equal-authority publication requirements.

    A valid group needs at least two evidence refs. When labels are available,
    refs must resolve and come from at least two distinct document ids so that
    duplicate chunks of one source cannot fabricate a conflict.
    """
    valid: list[tuple[str, ...]] = []
    for part in assessment.parts:
        if part.support is not EvidenceSupport.CONFLICTING:
            continue
        for group in part.conflict_groups:
            refs = tuple(dict.fromkeys(ref for ref in group if ref.strip()))
            if len(refs) < 2:
                continue
            if labels is not None:
                resolved = [labels[ref] for ref in refs if ref in labels]
                if len(resolved) < 2:
                    continue
                documents = {label.document_id for label in resolved}
                if len(documents) < 2:
                    continue
            valid.append(refs)
    return tuple(valid)


def has_validated_conflict(
    assessment: EvidenceAssessment,
    labels: Mapping[str, EvidenceLabel] | None = None,
) -> bool:
    """Return whether assessment carries publishable evidence↔evidence conflict."""
    return bool(validated_conflict_groups(assessment, labels))


def coverage_unanswered(
    analysis: QueryAnalysis,
    assessment: EvidenceAssessment,
) -> tuple[str, ...]:
    """Parts that are not supported by assessment (related_only is not support)."""
    from app.services.evidence import effectively_covering

    supported = {part.part_id for part in assessment.parts if effectively_covering(part)}
    return tuple(part.part_id for part in analysis.parts if part.part_id not in supported)


def resolve_business_status(
    analysis: QueryAnalysis,
    assessment: EvidenceAssessment,
    *,
    labels: Mapping[str, EvidenceLabel] | None = None,
    proposed: AnswerStatus | None = None,
) -> AnswerStatus:
    """Deterministically resolve a business status from analysis and assessment.

    Infrastructure failures must not call this path. Interaction is handled as a
    non-factual source_mode outcome. Conflict requires validated conflict groups;
    answerer-proposed conflict without groups is ignored.
    """
    if analysis.source_mode is SourceMode.INTERACTION:
        return AnswerStatus.INTERACTION
    if analysis.topic_action == "clarify" or (
        analysis.clarification_question and analysis.ambiguities
    ):
        if proposed is AnswerStatus.CLARIFICATION or analysis.topic_action == "clarify":
            return AnswerStatus.CLARIFICATION
    if has_validated_conflict(assessment, labels):
        return AnswerStatus.CONFLICT

    unanswered = coverage_unanswered(analysis, assessment)
    total = len(analysis.parts)
    answered = total - len(unanswered)
    if total == 0 or answered == 0:
        return AnswerStatus.ABSTAINED
    if unanswered:
        return AnswerStatus.PARTIAL
    covered = [
        part
        for part in assessment.parts
        if part.part_id not in set(unanswered)
        and part.support
        in {EvidenceSupport.SUPPORTS, EvidenceSupport.ABSENCE_ATTESTED}
    ]
    if covered and all(part.support is EvidenceSupport.ABSENCE_ATTESTED for part in covered):
        return AnswerStatus.ABSTAINED
    return AnswerStatus.ANSWERED


def check_status_invariants(
    answer: StructuredAnswer,
    analysis: QueryAnalysis,
    assessment: EvidenceAssessment,
    labels: Mapping[str, EvidenceLabel] | None = None,
) -> list[str]:
    """Validate status ↔ coverage / unanswered / conflict rules."""
    issues: list[str] = []
    part_ids = {part.part_id for part in analysis.parts}
    unanswered = set(answer.unanswered_part_ids)
    if unanswered - part_ids:
        issues.append(VALIDATION_STATUS_INVALID)
    claimed_parts = {claim.part_id for claim in answer.claims if claim.text.strip()}
    conflicting = has_validated_conflict(assessment, labels)
    nonempty_claims = tuple(claim for claim in answer.claims if claim.text.strip())

    status = answer.proposed_status
    if status is AnswerStatus.ANSWERED:
        if unanswered or (part_ids and claimed_parts != part_ids):
            issues.append(VALIDATION_STATUS_INVALID)
        if conflicting:
            issues.append(VALIDATION_STATUS_INVALID)
    elif status is AnswerStatus.PARTIAL:
        if not answer.claims or not unanswered:
            issues.append(VALIDATION_STATUS_INVALID)
    elif status is AnswerStatus.ABSTAINED:
        # Empty abstain, or attested absence-only claims with no unanswered gaps.
        if nonempty_claims and not _absence_only_claims(nonempty_claims):
            issues.append(VALIDATION_STATUS_INVALID)
        if unanswered and nonempty_claims:
            issues.append(VALIDATION_STATUS_INVALID)
    elif status is AnswerStatus.CLARIFICATION:
        if not answer.clarification_question:
            issues.append(VALIDATION_STATUS_INVALID)
    elif status is AnswerStatus.CONFLICT:
        if not conflicting:
            issues.append(VALIDATION_STATUS_INVALID)
    elif status is AnswerStatus.INTERACTION:
        if analysis.source_mode is not SourceMode.INTERACTION:
            issues.append(VALIDATION_STATUS_INVALID)
        if answer.claims:
            issues.append(VALIDATION_STATUS_INVALID)
    return issues


def supported_claim_parts(claims: Sequence[AnswerClaim]) -> set[str]:
    """Collect part IDs that carry at least one published claim."""
    return {claim.part_id for claim in claims}
