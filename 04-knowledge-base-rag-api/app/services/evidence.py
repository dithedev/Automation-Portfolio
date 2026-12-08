"""Label packed evidence and run conditional assessment with allowlist checks."""

from __future__ import annotations

from collections.abc import Sequence
from importlib.resources import files

from app.failures import (
    FailureReason,
    FailureStage,
    StructuredFailure,
    recontextualize_failure,
    structured_failure,
)
from app.indexing.errors import IndexValidationError
from app.ingestion.tokenization import Tokenizer
from app.providers.llm import LlmProvider, ParseMetadataSink, ServiceTier
from app.retrieval.models import PackedEvidence
from app.retrieval.packing import pack_evidence
from app.services.evidence_schemas import (
    EvidenceAssessment,
    EvidenceLabel,
    EvidenceSupport,
    PartAssessment,
)
from app.texts.prompt_assembly import SECTION_CANDIDATES, SECTION_QUERY_PLAN
from app.understanding.schemas import QueryAnalysis

_PROMPT = files("app.prompts").joinpath("assess_evidence.txt").read_text(encoding="utf-8").strip()


def assign_labels(
    packed: PackedEvidence,
    *,
    support_by_chunk: dict[str, EvidenceSupport] | None = None,
) -> tuple[EvidenceLabel, ...]:
    """Issue stable S1..Sn labels with citation URL shapes for packed items."""
    labels: list[EvidenceLabel] = []
    for index, item in enumerate(packed.items, start=1):
        hit = item.hit
        support = EvidenceSupport.SUPPORTS
        if support_by_chunk is not None:
            support = support_by_chunk.get(str(hit.chunk_id), EvidenceSupport.SUPPORTS)
        labels.append(
            EvidenceLabel(
                label=f"S{index}",
                chunk_id=hit.chunk_id,
                generation_id=hit.generation_id,
                document_id=hit.document_id,
                document_version=hit.document_version,
                section_anchor=hit.section_anchor,
                start_offset=hit.start_offset,
                end_offset=hit.end_offset,
                content_hash=hit.content_hash,
                excerpt=item.text,
                url=(
                    f"/v1/sources/{hit.document_id}"
                    f"?generation={hit.generation_id}#{hit.section_anchor}"
                ),
                support=support,
            )
        )
    return tuple(labels)


def label_allowlist(labels: Sequence[EvidenceLabel]) -> frozenset[str]:
    """Return the set of backend labels the model may cite."""
    return frozenset(label.label for label in labels)


def _merge_projected_support(
    current: EvidenceSupport | None,
    incoming: EvidenceSupport,
) -> EvidenceSupport:
    """Merge multi-part dispositions for one chunk without last-write-wins.

    Disagreeing supports collapse to RELATED_ONLY (fail-closed). Unanimous
    values are kept. ABSENCE_ATTESTED and SUPPORTS together are a disagreement.
    """
    if current is None:
        return incoming
    if current is incoming:
        return current
    return EvidenceSupport.RELATED_ONLY


def project_assessment_support(
    labels: tuple[EvidenceLabel, ...],
    assessment: EvidenceAssessment,
) -> tuple[EvidenceLabel, ...]:
    """Project part assessments onto S-labels with deterministic merge policy.

    Primary claim validation remains part-scoped; this projection is for
    prompt/label.support consumers. Conflicting dispositions for one chunk_id
    become RELATED_ONLY.
    """
    by_chunk: dict[str, EvidenceSupport] = {}
    label_ids = {label.label: label for label in labels}
    for assessed in assessment.parts:
        for evidence_id in assessed.selected_evidence_ids:
            chunk_key: str | None = None
            if evidence_id in label_ids:
                chunk_key = str(label_ids[evidence_id].chunk_id)
            else:
                for label in labels:
                    if str(label.chunk_id) == evidence_id:
                        chunk_key = evidence_id
                        break
            if chunk_key is None:
                continue
            by_chunk[chunk_key] = _merge_projected_support(
                by_chunk.get(chunk_key), assessed.support
            )
    if not by_chunk:
        return labels
    return tuple(
        label.model_copy(update={"support": by_chunk.get(str(label.chunk_id), label.support)})
        for label in labels
    )


def covering_support(support: EvidenceSupport) -> bool:
    """Return whether assessment support can cover a knowledge part."""
    return support in {EvidenceSupport.SUPPORTS, EvidenceSupport.ABSENCE_ATTESTED}


def effectively_covering(part: PartAssessment) -> bool:
    """Return whether a part assessment covers for recovery and publish status.

    SUPPORTS with nonempty ``missing_conditions`` is a typed gap: same fail-closed
    rule as ``fail_closed_gap_support``, applied before recovery decisions.
    ABSENCE_ATTESTED may carry gap descriptions while still covering absence.
    """
    if not covering_support(part.support):
        return False
    if part.support is EvidenceSupport.ABSENCE_ATTESTED:
        return True
    return not part.missing_conditions


def documented_lookup_gaps(
    analysis: QueryAnalysis,
    assessment: EvidenceAssessment,
) -> tuple[str, ...]:
    """Return documented_lookup part IDs that are not effectively covering."""
    from app.understanding.schemas import PartAnswerMode

    assessed_by_id = {part.part_id: part for part in assessment.parts}
    gaps: list[str] = []
    for part in analysis.parts:
        if part.answer_mode is not PartAnswerMode.DOCUMENTED_LOOKUP:
            continue
        assessed = assessed_by_id.get(part.part_id)
        if assessed is None or not effectively_covering(assessed):
            gaps.append(part.part_id)
    return tuple(gaps)


def force_pack_recovery(
    analysis: QueryAnalysis,
    assessment: EvidenceAssessment,
    *,
    pack_nonempty: bool,
) -> bool:
    """Whether nonempty pack + effective covering gaps should force KB recovery.

    Includes single-part documented_lookup gaps (SUPPORTS+missing_conditions or
    missing assessment), not only multi-part sibling crowding.
    """
    if not pack_nonempty:
        return False
    zero_covering = bool(assessment.parts) and not any(
        effectively_covering(part) for part in assessment.parts
    )
    return zero_covering or bool(documented_lookup_gaps(analysis, assessment))


def skip_conversation_only_recovery(
    analysis: QueryAnalysis,
    assessment: EvidenceAssessment,
    *,
    pack_nonempty: bool,
) -> bool:
    """Skip KB recovery when only VP/conversation need_recovery remains.

    True only when assessor asked for recovery, pack force is off, and every
    documented_lookup is already effectively covering.
    """
    if not assessment.need_recovery:
        return False
    if force_pack_recovery(analysis, assessment, pack_nonempty=pack_nonempty):
        return False
    return not documented_lookup_gaps(analysis, assessment)


def chunk_id_allowlist(packed: PackedEvidence) -> frozenset[str]:
    """Return candidate chunk IDs accepted by assessment."""
    return frozenset(str(item.hit.chunk_id) for item in packed.items)


def should_assess(
    analysis: QueryAnalysis,
    packed: PackedEvidence,
    *,
    token_budget: int,
) -> bool:
    """Decide whether the evidence state requires an assessment call."""
    if len(analysis.parts) >= 2:
        return True
    if "high_risk_retrieval" in analysis.risk_tags:
        return True
    if any(
        tag in analysis.risk_tags
        for tag in ("negative_or_exception_rule", "conflicting_evidence", "multi_source")
    ):
        return True
    if any(constraint.kind.value == "negation" for constraint in analysis.constraints):
        return True
    authorities = {item.hit.authority for item in packed.items}
    documents = {item.hit.document_id for item in packed.items}
    if len(authorities) > 1 or len(documents) > 1:
        return True
    if packed.discarded or packed.token_count > token_budget:
        return True
    if any(item.hit.is_exception for item in packed.items):
        return True
    return False


def pack_for_assessment(
    packed: PackedEvidence,
    *,
    token_budget: int,
    tokenizer: Tokenizer,
) -> PackedEvidence:
    """Repack candidates into the tighter assessment budget."""
    packed_items, discarded, token_count = pack_evidence(
        packed.items,
        token_budget=token_budget,
        tokenizer=tokenizer,
    )
    return PackedEvidence(
        generation_id=packed.generation_id,
        collection_name=packed.collection_name,
        mode=packed.mode,
        items=packed_items,
        token_count=token_count,
        discarded=discarded,
    )


def validate_assessment_ids(
    assessment: EvidenceAssessment,
    *,
    allowed_ids: frozenset[str],
) -> EvidenceAssessment:
    """Strip assessment IDs outside the candidate allowlist (fail-soft).

    Assessor citation noise must not become a terminal TECHNICAL_ERROR. Unknown
    selected/conflict IDs are dropped; SUPPORTS/CONFLICTING parts that lose all
    selections demote to IRRELEVANT so coverage stays fail-closed. Hard allowlist
    failures remain available for other stages.
    """
    rewritten: list[PartAssessment] = []
    changed = False
    for part in assessment.parts:
        selected = tuple(
            evidence_id
            for evidence_id in part.selected_evidence_ids
            if evidence_id in allowed_ids
        )
        if selected != part.selected_evidence_ids:
            changed = True
        groups: list[tuple[str, ...]] = []
        for group in part.conflict_groups:
            kept = tuple(evidence_id for evidence_id in group if evidence_id in allowed_ids)
            if kept != group:
                changed = True
            if kept:
                groups.append(kept)
        if tuple(groups) != part.conflict_groups:
            changed = True
        support = part.support
        if (
            not selected
            and support
            in {EvidenceSupport.SUPPORTS, EvidenceSupport.CONFLICTING}
        ):
            support = EvidenceSupport.IRRELEVANT
            changed = True
        if (
            selected == part.selected_evidence_ids
            and tuple(groups) == part.conflict_groups
            and support is part.support
        ):
            rewritten.append(part)
            continue
        rewritten.append(
            part.model_copy(
                update={
                    "selected_evidence_ids": selected,
                    "conflict_groups": tuple(groups),
                    "support": support,
                }
            )
        )
    if not changed:
        return assessment
    return assessment.model_copy(update={"parts": tuple(rewritten)})


def canonicalize_assessment_to_s_labels(
    assessment: EvidenceAssessment,
    labels: Sequence[EvidenceLabel],
) -> EvidenceAssessment:
    """Rewrite selected/conflict IDs to S-labels when the assessor cited chunk IDs.

    Knowledge claims must cite S-refs. Assessment allowlists accept chunk UUIDs,
    but leaving those UUIDs in ``selected_evidence_ids`` steers answer/repair
    models toward invalid knowledge refs and drops publishable parts on salvage.
    """
    by_chunk = {str(label.chunk_id): label.label for label in labels}
    label_ids = {label.label for label in labels}

    def _to_s(evidence_id: str) -> str | None:
        """Map one assessment id to an S-label, or None if unknown."""
        if evidence_id in label_ids:
            return evidence_id
        return by_chunk.get(evidence_id)

    rewritten: list[PartAssessment] = []
    changed = False
    for part in assessment.parts:
        selected: list[str] = []
        for evidence_id in part.selected_evidence_ids:
            mapped = _to_s(evidence_id)
            if mapped is None:
                changed = True
                continue
            if mapped != evidence_id:
                changed = True
            if mapped not in selected:
                selected.append(mapped)
        groups: list[tuple[str, ...]] = []
        for group in part.conflict_groups:
            mapped_ids: list[str] = []
            for evidence_id in group:
                mapped = _to_s(evidence_id)
                if mapped is not None:
                    mapped_ids.append(mapped)
            mapped_group = tuple(mapped_ids)
            if mapped_group != group:
                changed = True
            if mapped_group:
                groups.append(mapped_group)
        if tuple(selected) != part.selected_evidence_ids or tuple(groups) != part.conflict_groups:
            changed = True
            rewritten.append(
                part.model_copy(
                    update={
                        "selected_evidence_ids": tuple(selected),
                        "conflict_groups": tuple(groups),
                    }
                )
            )
        else:
            rewritten.append(part)
    if not changed:
        return assessment
    return assessment.model_copy(update={"parts": tuple(rewritten)})


def fail_closed_gap_support(assessment: EvidenceAssessment) -> EvidenceAssessment:
    """Downgrade SUPPORTS to RELATED_ONLY when missing_conditions marks a typed gap.

    Assessors sometimes emit supports together with a gap description for a
    sibling/related figure. That combination must not cover the part. Demotion
    sets ``need_recovery=True`` so KB recovery can still run before publish.
    """
    rewritten: list[PartAssessment] = []
    changed = False
    for part in assessment.parts:
        if part.missing_conditions and part.support is EvidenceSupport.SUPPORTS:
            rewritten.append(
                part.model_copy(
                    update={
                        "support": EvidenceSupport.RELATED_ONLY,
                        "need_recovery": True,
                    }
                )
            )
            changed = True
            continue
        rewritten.append(part)
    if not changed:
        return assessment
    parts = tuple(rewritten)
    return assessment.model_copy(
        update={
            "parts": parts,
            "need_recovery": any(part.need_recovery for part in parts),
        }
    )


def normalize_hypothesis_assessment(
    analysis: QueryAnalysis,
    assessment: EvidenceAssessment,
) -> EvidenceAssessment:
    """Treat selected evidence as supports when only a user hypothesis disagrees.

    User hypothesis/false premise is not KB evidence. If the assessor marked a
    part related_only (or conflicting without validated multi-source groups)
    while still selecting evidence, upgrade to supports so correction can cite
    those labels. Genuine equal-authority conflict_groups are preserved.
    """
    from app.understanding.schemas import ConstraintKind
    from app.validation.statuses import validated_conflict_groups

    has_hypothesis = any(
        constraint.kind is ConstraintKind.HYPOTHESIS for constraint in analysis.constraints
    )
    # Only typed user hypotheses activate this normalize. Free-text provenance
    # or assertion+digit heuristics must not upgrade assessor support.
    if not has_hypothesis:
        return assessment

    valid_conflict = bool(validated_conflict_groups(assessment))
    rewritten: list[PartAssessment] = []
    changed = False
    for part in assessment.parts:
        if not part.selected_evidence_ids:
            rewritten.append(part)
            continue
        if part.support is EvidenceSupport.RELATED_ONLY:
            rewritten.append(
                part.model_copy(
                    update={
                        "support": EvidenceSupport.SUPPORTS,
                        "conflict_groups": (),
                        "need_recovery": False,
                    }
                )
            )
            changed = True
            continue
        if (
            part.support is EvidenceSupport.CONFLICTING
            and not valid_conflict
            and not part.conflict_groups
        ):
            rewritten.append(
                part.model_copy(
                    update={
                        "support": EvidenceSupport.SUPPORTS,
                        "conflict_groups": (),
                        "need_recovery": False,
                    }
                )
            )
            changed = True
            continue
        rewritten.append(part)
    if not changed:
        return assessment
    parts = tuple(rewritten)
    return assessment.model_copy(
        update={
            "parts": parts,
            "need_recovery": any(part.need_recovery for part in parts),
        }
    )


class EvidenceAssessmentService:
    """Call the assessment model only when structural signals require it."""

    def __init__(
        self,
        provider: LlmProvider,
        *,
        model: str,
        max_output_tokens: int = 900,
        token_budget: int = 4500,
        tokenizer: Tokenizer,
        service_tier: ServiceTier | None = None,
        on_metadata: ParseMetadataSink | None = None,
    ) -> None:
        """Retain provider settings and assessment packing budget."""
        self._provider = provider
        self._model = model
        self._max_output_tokens = max_output_tokens
        self._token_budget = token_budget
        self._tokenizer = tokenizer
        self._service_tier = service_tier
        self._on_metadata = on_metadata

    async def assess(
        self,
        analysis: QueryAnalysis,
        packed: PackedEvidence,
        *,
        force: bool = False,
    ) -> tuple[EvidenceAssessment | None, PackedEvidence]:
        """Skip or run assessment; return None when the call is skipped."""
        assessment_pack = packed
        if packed.token_count > self._token_budget and packed.items:
            assessment_pack = pack_for_assessment(
                packed,
                token_budget=self._token_budget,
                tokenizer=self._tokenizer,
            )
        if not force and not should_assess(
            analysis,
            assessment_pack,
            token_budget=self._token_budget,
        ):
            return None, assessment_pack

        labels = assign_labels(assessment_pack)
        allowlist = label_allowlist(labels) | chunk_id_allowlist(assessment_pack)
        prompt = (
            _PROMPT.format(reasoning_effort="low")
            + SECTION_QUERY_PLAN
            + analysis.model_dump_json()
            + SECTION_CANDIDATES
            + "\n".join(
                f"{label.label}|{label.chunk_id}|{label.document_id}#"
                f"{label.section_anchor}|{label.excerpt}"
                for label in labels
            )
        )
        try:
            raw = await self._provider.parse(
                model=self._model,
                prompt=prompt,
                schema=EvidenceAssessment,
                reasoning_effort="low",
                max_output_tokens=self._max_output_tokens,
                service_tier=self._service_tier,
                on_metadata=self._on_metadata,
            )
        except StructuredFailure as exc:
            raise recontextualize_failure(exc, FailureStage.ASSESSMENT) from exc
        except IndexValidationError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise structured_failure(
                stage=FailureStage.ASSESSMENT,
                reason=FailureReason.INTERNAL,
                retryable=False,
            ) from exc

        validated = validate_assessment_ids(raw, allowed_ids=allowlist)
        validated = canonicalize_assessment_to_s_labels(validated, labels)
        need = validated.need_recovery or any(part.need_recovery for part in validated.parts)
        return validated.model_copy(update={"need_recovery": need}), assessment_pack


def default_supports_assessment(
    analysis: QueryAnalysis,
    packed: PackedEvidence,
) -> EvidenceAssessment:
    """Synthesize a supports assessment when the LLM call is skipped."""
    from app.retrieval.multipart import hit_part_ids

    labels = assign_labels(packed)
    by_part: dict[str, list[str]] = {part.part_id: [] for part in analysis.parts}
    if not by_part and analysis.parts:
        by_part = {analysis.parts[0].part_id: []}
    if not by_part:
        by_part = {"p1": []}
    for label, item in zip(labels, packed.items, strict=False):
        attributed = hit_part_ids(item.hit) or (next(iter(by_part)),)
        for part_id in attributed:
            by_part.setdefault(part_id, []).append(label.label)
    parts = tuple(
        PartAssessment(
            part_id=part_id,
            support=EvidenceSupport.SUPPORTS if selected else EvidenceSupport.IRRELEVANT,
            selected_evidence_ids=tuple(selected),
            need_recovery=not selected,
        )
        for part_id, selected in by_part.items()
    )
    return EvidenceAssessment(
        parts=parts
        or (
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.IRRELEVANT,
                need_recovery=True,
            ),
        ),
        need_recovery=any(part.need_recovery for part in parts),
    )
