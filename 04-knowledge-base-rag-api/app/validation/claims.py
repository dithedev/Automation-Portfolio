"""Validate claim identity, evidence refs, absence, and related_only restrictions."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from app.conversation.memory import HistoryLabel, role_value
from app.domain.enums import AnswerStatus, MessageRole
from app.services.answer_schemas import AnswerClaim, StructuredAnswer
from app.services.evidence_schemas import (
    EvidenceAssessment,
    EvidenceLabel,
    EvidenceSupport,
)
from app.texts.answering import (
    VALIDATION_ABSENCE_UNATTESTED,
    VALIDATION_CLAIM_INVALID,
    VALIDATION_EVIDENCE_KIND_INVALID,
    VALIDATION_MISSING_CONDITION_GAP,
    VALIDATION_RELATED_ONLY,
)
from app.understanding.schemas import QueryAnalysis

_S_PREFIX = "S"
_H_PREFIX = "H"


def _is_s_ref(ref: str) -> bool:
    """Return whether a citation id uses the knowledge S-namespace."""
    return ref.startswith(_S_PREFIX) and ref[1:].isdigit()


def _is_h_ref(ref: str) -> bool:
    """Return whether a citation id uses the history H-namespace."""
    return ref.startswith(_H_PREFIX) and ref[1:].isdigit()


def _part_assessment(
    assessment: EvidenceAssessment | None,
    part_id: str,
) -> EvidenceSupport | None:
    """Return the assessed support for one part, if present."""
    if assessment is None:
        return None
    for part in assessment.parts:
        if part.part_id == part_id:
            return part.support
    return None


def _part_selected_ids(
    assessment: EvidenceAssessment | None,
    part_id: str,
) -> frozenset[str]:
    """Return selected evidence ids for one part (labels and chunk UUIDs)."""
    if assessment is None:
        return frozenset()
    for part in assessment.parts:
        if part.part_id == part_id:
            return frozenset(part.selected_evidence_ids)
    return frozenset()


def check_claim_evidence_kinds(
    answer: StructuredAnswer,
    *,
    s_labels: Mapping[str, EvidenceLabel],
    history_labels: Mapping[str, HistoryLabel],
) -> list[str]:
    """Enforce typed evidence_kind vs S/H namespaces and message roles.

    ASSISTANT history is never admissible as claim evidence. USER history may
    support conversation-kind claims only. Knowledge-kind claims require S refs.
    """
    issues: list[str] = []
    for claim in answer.claims:
        if not claim.evidence_refs:
            continue
        if claim.evidence_kind == "knowledge":
            for ref in claim.evidence_refs:
                if _is_h_ref(ref) or ref in history_labels:
                    issues.append(VALIDATION_EVIDENCE_KIND_INVALID)
                    break
                if ref not in s_labels and not _is_s_ref(ref):
                    issues.append(VALIDATION_EVIDENCE_KIND_INVALID)
                    break
            continue
        if claim.evidence_kind == "conversation":
            for ref in claim.evidence_refs:
                if _is_s_ref(ref) or ref in s_labels:
                    issues.append(VALIDATION_EVIDENCE_KIND_INVALID)
                    break
                history = history_labels.get(ref)
                if history is None or not _is_h_ref(ref):
                    issues.append(VALIDATION_EVIDENCE_KIND_INVALID)
                    break
                if role_value(history.role) != MessageRole.USER.value:
                    issues.append(VALIDATION_EVIDENCE_KIND_INVALID)
                    break
            continue
        issues.append(VALIDATION_EVIDENCE_KIND_INVALID)
    return issues


def check_claims(
    answer: StructuredAnswer,
    analysis: QueryAnalysis,
    labels: Mapping[str, EvidenceLabel],
    *,
    assessment: EvidenceAssessment | None = None,
    history_labels: Mapping[str, HistoryLabel] | None = None,
) -> list[str]:
    """Ensure claim/part IDs and evidence refs stay within allowlists."""
    issues: list[str] = []
    history = history_labels or {}
    part_ids = {part.part_id for part in analysis.parts}
    seen_claims: set[str] = set()
    for claim in answer.claims:
        if claim.claim_id in seen_claims:
            issues.append(VALIDATION_CLAIM_INVALID)
        seen_claims.add(claim.claim_id)
        if part_ids and claim.part_id not in part_ids:
            issues.append(VALIDATION_CLAIM_INVALID)
        if not claim.evidence_refs:
            issues.append(VALIDATION_CLAIM_INVALID)
            continue

        if claim.evidence_kind == "conversation":
            # Namespace/role rules live in check_claim_evidence_kinds.
            continue

        selected = _part_selected_ids(assessment, claim.part_id)
        part_support = _part_assessment(assessment, claim.part_id)
        supports_only_related = True
        has_absence_attested = False
        has_positive_support = False
        for ref in claim.evidence_refs:
            if _is_h_ref(ref) or ref in history:
                issues.append(VALIDATION_CLAIM_INVALID)
                continue
            label = labels.get(ref)
            if label is None:
                issues.append(VALIDATION_CLAIM_INVALID)
                continue
            if selected and ref not in selected and str(label.chunk_id) not in selected:
                # Covering parts may cite additional packed S-labels beyond the
                # assessor's selected set; number attestation still fail-closes
                # unsupported numerals. Non-covering parts stay selected-bound.
                if part_support not in {
                    EvidenceSupport.SUPPORTS,
                    EvidenceSupport.ABSENCE_ATTESTED,
                }:
                    issues.append(VALIDATION_CLAIM_INVALID)
            effective = part_support if part_support is not None else label.support
            if effective is EvidenceSupport.IRRELEVANT:
                issues.append(VALIDATION_CLAIM_INVALID)
            if effective is not EvidenceSupport.RELATED_ONLY:
                supports_only_related = False
            if effective is EvidenceSupport.ABSENCE_ATTESTED:
                has_absence_attested = True
            if effective is EvidenceSupport.SUPPORTS:
                has_positive_support = True
        if supports_only_related:
            issues.append(VALIDATION_RELATED_ONLY)
        if claim.claim_type == "absence":
            if not has_absence_attested:
                issues.append(VALIDATION_ABSENCE_UNATTESTED)
        elif has_absence_attested and not has_positive_support:
            # Non-absence claims may not rely solely on absence_attested labels.
            issues.append(VALIDATION_ABSENCE_UNATTESTED)
    for evidence_id in answer.conflicting_evidence_ids:
        if evidence_id not in labels:
            issues.append(VALIDATION_CLAIM_INVALID)

    if assessment is not None and answer.proposed_status in {
        AnswerStatus.ANSWERED,
        AnswerStatus.PARTIAL,
    }:
        claims_by_part: dict[str, list[AnswerClaim]] = {}
        for claim in answer.claims:
            claims_by_part.setdefault(claim.part_id, []).append(claim)
        for part in assessment.parts:
            if not part.missing_conditions:
                continue
            if part.support is EvidenceSupport.ABSENCE_ATTESTED:
                continue
            part_claims = claims_by_part.get(part.part_id, ())
            if not part_claims:
                continue
            # S-pack gaps do not block parts covered only by conversation claims.
            if all(claim.evidence_kind == "conversation" for claim in part_claims):
                continue
            issues.append(VALIDATION_MISSING_CONDITION_GAP)
    return issues


def claim_refs(claims: Sequence[AnswerClaim]) -> frozenset[str]:
    """Collect every evidence label referenced by claims."""
    refs: set[str] = set()
    for claim in claims:
        refs.update(claim.evidence_refs)
    return frozenset(refs)
