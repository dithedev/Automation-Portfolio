"""Retrieve-first direct-grounded contract: one LLM call projecting into FULL contracts."""

from __future__ import annotations

from dataclasses import dataclass
from importlib.resources import files
from typing import Literal
from uuid import UUID

from app.conversation.memory import HistoryLabel, user_history_allowlist
from app.domain.enums import AnswerStatus
from app.failures import (
    FailureReason,
    FailureStage,
    StructuredFailure,
    recontextualize_failure,
    structured_failure,
)
from app.providers.llm import Effort, LlmProvider, ParseMetadataSink, ServiceTier
from app.services.answer_schemas import AnswerClaim, StructuredAnswer
from app.services.evidence import (
    fail_closed_gap_support,
    label_allowlist,
    normalize_hypothesis_assessment,
    project_assessment_support,
    validate_assessment_ids,
)
from app.services.evidence_schemas import (
    EvidenceAssessment,
    EvidenceLabel,
    EvidenceRecord,
    PartAssessment,
)
from app.texts.prompt_assembly import (
    DIRECT_MEMORY_PREAMBLE,
    SECTION_EVIDENCE_LABELS,
    SECTION_USER_QUESTION,
)
from app.understanding.risk_router import TurnSignals, select_analysis_effort
from app.understanding.schemas import (
    ConstraintMention,
    EntityMention,
    GoalLabel,
    QueryAnalysis,
    QueryPart,
    RiskTag,
    SourceMode,
)
from app.understanding.validation import validate_analysis_output
from app.validation.derivation_permission import (
    B1PublicationPlan,
    build_b1_publication_plan,
    strip_claims_outside_allowlist,
)
from app.validation.hypothesis_coverage import (
    align_documented_absence_publication,
    apply_hypothesis_coverage,
    coerce_claims_for_absence_attested,
)
from app.validation.pipeline import ValidationResult, validate_structured_answer

_PROMPT = files("app.prompts").joinpath("direct_grounded.txt").read_text(encoding="utf-8").strip()

EscalateReason = Literal[
    "none",
    "prefer_full",
    "insufficient_evidence",
    "multipart_planning",
    "b1_structure",
    "conflict_unresolved",
    "calculation",
    "ambiguity",
    "memory_referent",
]


class DirectGroundedResult(EvidenceRecord):
    """One structured response covering analysis, disposition, and claims."""

    resolved_question: str
    detected_language: str
    answer_language: str
    retrieval_language: Literal["en"] = "en"
    source_mode: SourceMode
    goals: tuple[GoalLabel, ...] = ()
    parts: tuple[QueryPart, ...] = ()
    entities: tuple[EntityMention, ...] = ()
    constraints: tuple[ConstraintMention, ...] = ()
    used_message_ids: tuple[UUID, ...] = ()
    ambiguities: tuple[str, ...] = ()
    clarification_question: str | None = None
    risk_tags: tuple[RiskTag, ...] = ()
    topic_action: Literal["continue", "switch", "clarify"] = "continue"
    referent_resolution: Literal["none", "resolved", "ambiguous"] = "none"
    referent_candidates: tuple[str, ...] = ()
    assessment_parts: tuple[PartAssessment, ...] = ()
    need_recovery: bool = False
    recovery_queries: tuple[str, ...] = ()
    proposed_status: AnswerStatus
    claims: tuple[AnswerClaim, ...] = ()
    unanswered_part_ids: tuple[str, ...] = ()
    conflicting_evidence_ids: tuple[str, ...] = ()
    answer_structure: str = "claims"
    escalate_reason: EscalateReason = "none"


@dataclass(frozen=True, slots=True)
class DirectPublishable:
    """Validated direct candidate ready for verify/publish (or early exit)."""

    analysis: QueryAnalysis
    assessment: EvidenceAssessment | None
    structured: StructuredAnswer
    labels: tuple[EvidenceLabel, ...]
    publication: B1PublicationPlan
    validation: ValidationResult | None
    early_exit: bool
    b1_early_abstain: bool = False


@dataclass(frozen=True, slots=True)
class DirectCandidateDecision:
    """Outcome of projecting and validating one direct LLM result."""

    publishable: DirectPublishable | None
    reject_reason: str | None


def to_query_analysis(
    result: DirectGroundedResult,
    *,
    reasoning_effort: Effort,
) -> QueryAnalysis:
    """Project analysis fields without inventing empty structures."""
    return QueryAnalysis(
        resolved_question=result.resolved_question,
        detected_language=result.detected_language,
        answer_language=result.answer_language,
        retrieval_language=result.retrieval_language,
        source_mode=result.source_mode,
        goals=result.goals,
        parts=result.parts,
        entities=result.entities,
        constraints=result.constraints,
        used_message_ids=result.used_message_ids,
        ambiguities=result.ambiguities,
        clarification_question=result.clarification_question,
        risk_tags=result.risk_tags,
        topic_action=result.topic_action,
        referent_resolution=result.referent_resolution,
        referent_candidates=result.referent_candidates,
        reasoning_effort=reasoning_effort,
    )


def to_evidence_assessment(result: DirectGroundedResult) -> EvidenceAssessment:
    """Project disposition fields into EvidenceAssessment."""
    need = result.need_recovery or any(part.need_recovery for part in result.assessment_parts)
    return EvidenceAssessment(
        parts=result.assessment_parts,
        need_recovery=need,
        recovery_queries=result.recovery_queries,
    )


def to_structured_answer(result: DirectGroundedResult) -> StructuredAnswer:
    """Project claim/status fields into StructuredAnswer."""
    return StructuredAnswer(
        proposed_status=result.proposed_status,
        claims=result.claims,
        unanswered_part_ids=result.unanswered_part_ids,
        clarification_question=result.clarification_question,
        conflicting_evidence_ids=result.conflicting_evidence_ids,
        answer_structure=result.answer_structure,
    )


def select_direct_effort(
    *,
    question: str,
    is_follow_up: bool,
    message_count: int,
) -> Effort:
    """Choose direct-call effort from pre-analysis turn signals."""
    return select_analysis_effort(
        TurnSignals(
            question_chars=len(question.strip()),
            message_count=message_count,
            is_follow_up=is_follow_up,
        )
    )


def _early_exit_publishable(
    analysis: QueryAnalysis,
    *,
    status: AnswerStatus,
) -> DirectCandidateDecision:
    """Publish clarification or interaction without retrieval validation."""
    structured = StructuredAnswer(
        proposed_status=status,
        claims=(),
        unanswered_part_ids=(),
        clarification_question=(
            analysis.clarification_question if status is AnswerStatus.CLARIFICATION else None
        ),
    )
    return DirectCandidateDecision(
        publishable=DirectPublishable(
            analysis=analysis,
            assessment=None,
            structured=structured,
            labels=(),
            publication=B1PublicationPlan(
                b1_active=False,
                permissions=(),
                normal_publishable_part_ids=frozenset(),
                conflict_publishable_part_ids=frozenset(),
                allowed_part_ids=frozenset(),
            ),
            validation=None,
            early_exit=True,
        ),
        reject_reason=None,
    )


def candidate_is_publishable(
    result: DirectGroundedResult,
    *,
    question: str,
    labels: tuple[EvidenceLabel, ...],
    generation_id: UUID,
    reasoning_effort: Effort,
    history_labels: tuple[HistoryLabel, ...] = (),
    is_follow_up: bool = False,
) -> DirectCandidateDecision:
    """Run existing validators; reject without publishing on any failure."""
    if result.escalate_reason != "none":
        return DirectCandidateDecision(
            publishable=None,
            reject_reason=f"escalate:{result.escalate_reason}",
        )
    if result.need_recovery or any(part.need_recovery for part in result.assessment_parts):
        return DirectCandidateDecision(
            publishable=None,
            reject_reason="need_recovery",
        )

    try:
        from app.understanding.referents import apply_force_clarify

        analysis = to_query_analysis(result, reasoning_effort=reasoning_effort)
        analysis = apply_force_clarify(
            analysis,
            question=question,
            history_labels=history_labels,
        )
        if analysis.source_mode is SourceMode.INTERACTION:
            validate_analysis_output(analysis, original_question=question)
            return _early_exit_publishable(analysis, status=AnswerStatus.INTERACTION)
        if analysis.topic_action == "clarify":
            validate_analysis_output(analysis, original_question=question)
            return _early_exit_publishable(analysis, status=AnswerStatus.CLARIFICATION)
        if not analysis.parts:
            reason = (
                "escalate:memory_referent"
                if is_follow_up or history_labels
                else "escalate:prefer_full"
            )
            return DirectCandidateDecision(publishable=None, reject_reason=reason)
        validate_analysis_output(analysis, original_question=question)
    except Exception as exc:  # noqa: BLE001 - treat any analysis gate failure as reject
        return DirectCandidateDecision(
            publishable=None,
            reject_reason=f"analysis:{type(exc).__name__}",
        )

    # Conversation/mixed abstain always escalates. Knowledge abstain with session
    # history/follow-up also escalates so FULL can publish USER-H conversation claims.
    # Cold knowledge abstain with a nonempty retrieval pack also escalates so FULL can
    # run recovery rather than publishing a premature empty-pack abstain.
    if result.proposed_status is AnswerStatus.ABSTAINED or not result.claims:
        if analysis.source_mode in {SourceMode.CONVERSATION, SourceMode.MIXED} or (
            is_follow_up or bool(history_labels)
        ):
            return DirectCandidateDecision(
                publishable=None,
                reject_reason="escalate:memory_referent",
            )
        if labels:
            return DirectCandidateDecision(
                publishable=None,
                reject_reason="escalate:insufficient_evidence",
            )

    if not result.assessment_parts:
        return DirectCandidateDecision(
            publishable=None,
            reject_reason="empty_assessment",
        )

    try:
        assessment = to_evidence_assessment(result)
        allowlist = label_allowlist(labels) | frozenset(str(label.chunk_id) for label in labels)
        # chunk ids from labels cover packed items; also accept S-labels
        validate_assessment_ids(assessment, allowed_ids=allowlist)
        assessment = fail_closed_gap_support(normalize_hypothesis_assessment(analysis, assessment))
        labels = project_assessment_support(labels, assessment)
    except StructuredFailure:
        return DirectCandidateDecision(
            publishable=None,
            reject_reason="assessment_allowlist",
        )
    except Exception as exc:  # noqa: BLE001
        return DirectCandidateDecision(
            publishable=None,
            reject_reason=f"assessment:{type(exc).__name__}",
        )

    # Typed omission gap: missing_conditions without absence attestation cannot
    # publish as answered/partial coverage via false SUPPORTS.
    from app.services.evidence_schemas import EvidenceSupport as _EvidenceSupport

    gap_parts = {
        part.part_id
        for part in assessment.parts
        if part.missing_conditions and part.support is not _EvidenceSupport.ABSENCE_ATTESTED
    }
    if gap_parts and result.proposed_status in {
        AnswerStatus.ANSWERED,
        AnswerStatus.PARTIAL,
    }:
        return DirectCandidateDecision(
            publishable=None,
            reject_reason="escalate:insufficient_evidence",
        )

    publication = build_b1_publication_plan(
        analysis,
        assessment,
        user_history_available=bool(user_history_allowlist(history_labels)),
    )

    if publication.b1_active and not publication.allowed_part_ids:
        unanswered = tuple(part.part_id for part in analysis.parts)
        structured = StructuredAnswer(
            proposed_status=AnswerStatus.ABSTAINED,
            claims=(),
            unanswered_part_ids=unanswered,
            clarification_question=None,
            conflicting_evidence_ids=(),
            answer_structure="claims",
        )
        return DirectCandidateDecision(
            publishable=DirectPublishable(
                analysis=analysis,
                assessment=assessment,
                structured=structured,
                labels=labels,
                publication=publication,
                validation=None,
                early_exit=False,
                b1_early_abstain=True,
            ),
            reject_reason=None,
        )

    structured = to_structured_answer(result)
    if publication.b1_active:
        knowledge_part_ids = (
            publication.normal_publishable_part_ids | publication.conflict_publishable_part_ids
        )
        structured = structured.model_copy(
            update={
                "claims": strip_claims_outside_allowlist(
                    structured.claims,
                    publication.allowed_part_ids,
                    knowledge_part_ids=knowledge_part_ids,
                )
            }
        )

    structured, assessment = align_documented_absence_publication(
        structured, assessment
    )
    structured = coerce_claims_for_absence_attested(structured, assessment)
    structured = apply_hypothesis_coverage(
        analysis, structured, assessment, labels
    )
    labels = project_assessment_support(labels, assessment)

    validation = validate_structured_answer(
        structured,
        analysis=analysis,
        assessment=assessment,
        labels=labels,
        generation_id=generation_id,
        history_labels=history_labels,
    )
    if not validation.ok:
        codes = ",".join(issue.code for issue in validation.issues) or "validation"
        return DirectCandidateDecision(
            publishable=None,
            reject_reason=f"validation:{codes}",
        )

    return DirectCandidateDecision(
        publishable=DirectPublishable(
            analysis=analysis,
            assessment=assessment,
            structured=structured,
            labels=labels,
            publication=publication,
            validation=validation,
            early_exit=False,
        ),
        reject_reason=None,
    )


class DirectGroundedService:
    """Produce one grounded analysis+disposition+answer proposal from packed labels."""

    def __init__(
        self,
        provider: LlmProvider,
        *,
        model: str,
        max_output_tokens: int = 2200,
        service_tier: ServiceTier | None = None,
        on_metadata: ParseMetadataSink | None = None,
    ) -> None:
        """Retain provider and output budget for the direct parse."""
        self._provider = provider
        self._model = model
        self._max_output_tokens = max_output_tokens
        self._service_tier = service_tier
        self._on_metadata = on_metadata

    async def generate(
        self,
        question: str,
        *,
        labels: tuple[EvidenceLabel, ...],
        effort: Effort,
        memory_block: str | None = None,
    ) -> DirectGroundedResult:
        """Call the direct grounded model with question and labeled evidence."""
        memory = ""
        if memory_block and memory_block.strip():
            memory = DIRECT_MEMORY_PREAMBLE + memory_block.strip()
        prompt = (
            _PROMPT.format(reasoning_effort=effort)
            + memory
            + SECTION_USER_QUESTION
            + question.strip()
            + SECTION_EVIDENCE_LABELS
            + "\n".join(
                f"{label.label}|{label.chunk_id}|{label.document_id}#"
                f"{label.section_anchor}|{label.excerpt}"
                for label in labels
            )
        )
        try:
            return await self._provider.parse(
                model=self._model,
                prompt=prompt,
                schema=DirectGroundedResult,
                reasoning_effort=effort,
                max_output_tokens=self._max_output_tokens,
                service_tier=self._service_tier,
                on_metadata=self._on_metadata,
            )
        except StructuredFailure as exc:
            raise recontextualize_failure(exc, FailureStage.ANSWER) from exc
        except Exception as exc:  # noqa: BLE001
            raise structured_failure(
                stage=FailureStage.ANSWER,
                reason=FailureReason.INTERNAL,
                retryable=False,
            ) from exc


__all__ = [
    "DirectCandidateDecision",
    "DirectGroundedResult",
    "DirectGroundedService",
    "DirectPublishable",
    "EscalateReason",
    "candidate_is_publishable",
    "select_direct_effort",
    "to_evidence_assessment",
    "to_query_analysis",
    "to_structured_answer",
]
