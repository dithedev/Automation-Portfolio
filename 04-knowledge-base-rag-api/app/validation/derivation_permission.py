"""B1 part-level publication permissions without constraint-trust inference."""

from __future__ import annotations

from dataclasses import dataclass

from app.services.answer_schemas import AnswerClaim
from app.services.evidence_schemas import EvidenceAssessment, EvidenceSupport
from app.understanding.codes import PublicationDenialCode
from app.understanding.schemas import PartAnswerMode, QueryAnalysis, SourceMode
from app.understanding.validation import is_b1_active
from app.validation.statuses import validated_conflict_groups


@dataclass(frozen=True, slots=True)
class PartPermissionRecord:
    """Safe part-level publication decision under B1 (no constraint trust claims)."""

    part_id: str
    answer_mode: PartAnswerMode
    evidence_supported: bool
    selected_evidence_ids: tuple[str, ...]
    publishable: bool
    calculation_allowed: bool
    denial_reason: PublicationDenialCode | None


@dataclass(frozen=True, slots=True)
class B1PublicationPlan:
    """Aggregate allowlists for a B1-active turn; empty when B1 is inactive."""

    b1_active: bool
    permissions: tuple[PartPermissionRecord, ...]
    normal_publishable_part_ids: frozenset[str]
    conflict_publishable_part_ids: frozenset[str]
    allowed_part_ids: frozenset[str]


def _empty_plan(*, b1_active: bool) -> B1PublicationPlan:
    """Build a no-op publication plan."""
    return B1PublicationPlan(
        b1_active=b1_active,
        permissions=(),
        normal_publishable_part_ids=frozenset(),
        conflict_publishable_part_ids=frozenset(),
        allowed_part_ids=frozenset(),
    )


def _conflict_publishable_part_ids(assessment: EvidenceAssessment) -> frozenset[str]:
    """Return parts admitted by the existing validated conflict-groups gate."""
    if not validated_conflict_groups(assessment):
        return frozenset()
    admitted: set[str] = set()
    for assessed in assessment.parts:
        if assessed.support is not EvidenceSupport.CONFLICTING:
            continue
        part_view = EvidenceAssessment(parts=(assessed,), need_recovery=False)
        if validated_conflict_groups(part_view):
            admitted.add(assessed.part_id)
    return frozenset(admitted)


def _conversation_candidate_part_ids(
    analysis: QueryAnalysis,
    *,
    user_history_available: bool,
) -> frozenset[str]:
    """Return parts eligible for conversation-claim generation under B1.

    Requires packed USER history. Turn-wide CONVERSATION opens all parts;
    otherwise only VERIFY_PREMISE parts are candidates. No content matching.
    """
    if not user_history_available:
        return frozenset()
    if analysis.source_mode is SourceMode.CONVERSATION:
        return frozenset(part.part_id for part in analysis.parts)
    return frozenset(
        part.part_id for part in analysis.parts if part.answer_mode is PartAnswerMode.VERIFY_PREMISE
    )


def build_b1_publication_plan(
    analysis: QueryAnalysis,
    assessment: EvidenceAssessment,
    *,
    user_history_available: bool = False,
) -> B1PublicationPlan:
    """Compute part allowlists for B1 turns; bypass entirely when inactive.

    S-supported publication (normal_publishable) is unchanged. When USER history
    H-labels exist, conversation generation candidates are unioned into
    allowed_part_ids (CONVERSATION → all parts; else VERIFY_PREMISE only).
    Does not mutate assessment and does not infer constraint-level attestation
    from SUPPORTS. Calculation permission is always denied under B1.
    """
    if not is_b1_active(analysis):
        return _empty_plan(b1_active=False)

    by_part = {part.part_id: part for part in assessment.parts}
    permissions: list[PartPermissionRecord] = []
    normal: set[str] = set()

    for part in analysis.parts:
        assessed = by_part.get(part.part_id)
        selected = assessed.selected_evidence_ids if assessed is not None else ()
        supported = assessed is not None and assessed.support is EvidenceSupport.SUPPORTS
        publishable = supported and bool(selected)
        if not supported:
            denial: PublicationDenialCode | None = PublicationDenialCode.NOT_SUPPORTED
        elif not selected:
            denial = PublicationDenialCode.NO_SELECTED_EVIDENCE
        else:
            denial = None
            normal.add(part.part_id)
        permissions.append(
            PartPermissionRecord(
                part_id=part.part_id,
                answer_mode=part.answer_mode,
                evidence_supported=supported,
                selected_evidence_ids=tuple(selected),
                publishable=publishable,
                calculation_allowed=False,
                denial_reason=denial,
            )
        )

    normal_ids = frozenset(normal)
    conflict_ids = _conflict_publishable_part_ids(assessment)
    conversation_ids = _conversation_candidate_part_ids(
        analysis,
        user_history_available=user_history_available,
    )
    return B1PublicationPlan(
        b1_active=True,
        permissions=tuple(permissions),
        normal_publishable_part_ids=normal_ids,
        conflict_publishable_part_ids=conflict_ids,
        allowed_part_ids=normal_ids | conflict_ids | conversation_ids,
    )


def strip_claims_outside_allowlist(
    claims: tuple[AnswerClaim, ...],
    allowed_part_ids: frozenset[str],
    *,
    knowledge_part_ids: frozenset[str] | None = None,
) -> tuple[AnswerClaim, ...]:
    """Drop claims outside generation/knowledge allowlists; then drop empties.

    When ``knowledge_part_ids`` is provided, knowledge-kind claims must land on
    that S/conflict set; conversation-kind claims use ``allowed_part_ids``.
    When omitted, every claim uses ``allowed_part_ids`` (legacy behavior).
    """
    knowledge_ids = knowledge_part_ids if knowledge_part_ids is not None else allowed_part_ids
    kept: list[AnswerClaim] = []
    for claim in claims:
        if not str(claim.text).strip():
            continue
        if claim.evidence_kind == "conversation":
            if claim.part_id not in allowed_part_ids:
                continue
        elif claim.part_id not in knowledge_ids:
            continue
        kept.append(claim)
    return tuple(kept)
