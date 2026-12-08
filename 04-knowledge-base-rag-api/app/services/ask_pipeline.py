"""End-to-end ask path: analysis → multi-part retrieve → assess → answer → validate."""

from __future__ import annotations

import json
import traceback
from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from uuid import UUID

from app.config import Settings
from app.constants import EVENT_ASK_SOFT_ERROR
from app.conversation.memory import HistoryLabel, role_value, user_history_allowlist
from app.domain.enums import AnswerStatus, MessageRole
from app.failures import (
    FailureStage,
    StructuredFailure,
    map_legacy_index_validation_message,
)
from app.indexing.embeddings import DenseEmbeddingService
from app.indexing.errors import IndexValidationError
from app.ingestion.tokenization import TiktokenTokenizer
from app.observability.ask_request_context import (
    get_ask_side_channel,
    persist_latency_snapshot,
    resolve_debug_trace_dir,
)
from app.observability.latency import (
    LatencyReasonCode,
    LatencyRecorder,
    LatencyTrace,
    StageName,
)
from app.observability.logging import emit_event, sanitize_exception_text
from app.providers.deadline import ensure_deadline
from app.providers.llm import (
    LlmCallStage,
    LlmProvider,
    ParseCallMetadata,
    ParseMetadataSink,
)
from app.providers.openai_llm import OpenAILlmProvider
from app.repositories.database import Database
from app.repositories.qdrant import QdrantIndexRepository
from app.repositories.unit_of_work import UnitOfWork
from app.retrieval.models import RetrievalTrace, SearchMode
from app.retrieval.query_cache import QueryEmbeddingLRU
from app.retrieval.recovery import (
    build_recovery_query_targets,
    lookup_gaps_for_empty_force_targets,
)
from app.services.answer_schemas import (
    AnswerClaim,
    CoverageSummary,
    PublishedAnswer,
    PublishedClaim,
    PublishedSource,
    StructuredAnswer,
)
from app.services.answering import AnsweringService
from app.services.direct_grounded import (
    DirectGroundedService,
    candidate_is_publishable,
    select_direct_effort,
)
from app.services.evidence import (
    EvidenceAssessmentService,
    assign_labels,
    default_supports_assessment,
    documented_lookup_gaps,
    effectively_covering,
    fail_closed_gap_support,
    force_pack_recovery,
    label_allowlist,
    normalize_hypothesis_assessment,
    project_assessment_support,
    skip_conversation_only_recovery,
)
from app.services.evidence_schemas import EvidenceAssessment, EvidenceLabel
from app.services.retrieval import RetrievalService
from app.services.verification import VerificationService
from app.services.verifier_codes import (
    VerifierIssueCode,
    normalize_validation_code,
    normalize_verify_code,
)
from app.texts.answering import VALIDATION_MISSING_PUBLISHABLE_PART
from app.texts.api import CLARIFICATION_FALLBACK
from app.understanding.referents import apply_force_clarify
from app.understanding.risk_router import (
    CallBudget,
    TurnSignals,
    remaining_calls,
    repair_allowed,
    select_call_budget,
    with_prior_spend,
)
from app.understanding.schemas import QueryAnalysis, SourceMode
from app.understanding.service import QueryAnalysisService
from app.validation.derivation_permission import (
    B1PublicationPlan,
    build_b1_publication_plan,
    strip_claims_outside_allowlist,
)
from app.validation.hypothesis_coverage import (
    align_documented_absence_publication,
    apply_hypothesis_coverage,
    coerce_claims_for_absence_attested,
    completeness_target_part_ids,
    uncovered_publishable_part_ids,
)
from app.validation.pipeline import ValidationIssue, ValidationResult, validate_structured_answer
from app.validation.statuses import grounded_allowed


def _is_history_ref(ref: str) -> bool:
    """Return whether a citation id uses the history H-namespace."""
    return ref.startswith("H") and ref[1:].isdigit()


def _coerce_user_history_claim_kind(
    claim: AnswerClaim,
    history_by_label: Mapping[str, HistoryLabel],
) -> AnswerClaim:
    """Mark USER-H-only claims as conversation evidence when kind is omitted.

    Never coerces ``absence`` claims: conversation kind would skip S-attestation
    checks and could salvage fabricated “not in history” siblings.
    """
    if (
        claim.evidence_kind == "conversation"
        or claim.claim_type == "absence"
        or not claim.evidence_refs
    ):
        return claim
    for ref in claim.evidence_refs:
        if not _is_history_ref(ref):
            return claim
        history = history_by_label.get(ref)
        if history is None or role_value(history.role) != MessageRole.USER.value:
            return claim
    return claim.model_copy(update={"evidence_kind": "conversation"})


def _trial_answer_for_claims(
    claims: tuple[AnswerClaim, ...],
    *,
    analysis: QueryAnalysis,
) -> StructuredAnswer:
    """Build a status-consistent trial answer for a claim subset."""
    covered = {claim.part_id for claim in claims}
    unanswered = tuple(part.part_id for part in analysis.parts if part.part_id not in covered)
    if not claims:
        status = AnswerStatus.ABSTAINED
        unanswered = tuple(part.part_id for part in analysis.parts)
    elif unanswered:
        status = AnswerStatus.PARTIAL
    else:
        status = AnswerStatus.ANSWERED
    return StructuredAnswer(
        proposed_status=status,
        claims=claims,
        unanswered_part_ids=unanswered,
        clarification_question=None,
        conflicting_evidence_ids=(),
        answer_structure="claims",
    )


@dataclass(frozen=True, slots=True)
class _CompletenessPassResult:
    """Internal result of one coverage + optional completeness-repair pass."""

    structured: StructuredAnswer
    validation_ok: bool
    repaired: bool
    llm_calls_delta: int
    missing_publishable_part_ids: tuple[str, ...]
    notes: tuple[str, ...]
    terminal_branch: str | None


async def _coverage_with_optional_completeness_repair(
    *,
    structured: StructuredAnswer,
    analysis: QueryAnalysis,
    assessment: EvidenceAssessment,
    labels: tuple[EvidenceLabel, ...] | Sequence[EvidenceLabel],
    generation_id: UUID,
    history_labels: Sequence[HistoryLabel],
    publication: B1PublicationPlan,
    verifier: VerificationService,
    budget: CallBudget,
    llm_calls: int,
    already_repaired: bool,
    strip_claims: Callable[[StructuredAnswer], StructuredAnswer],
) -> _CompletenessPassResult:
    """Recompute coverage; one targeted repair if publishable parts were omitted.

    Does not retry until success. If repair is skipped or still incomplete, returns
    honest PARTIAL/ABSTAINED coverage. Never invents evidence.
    """
    label_tuple = tuple(labels)
    notes: list[str] = []
    repaired = already_repaired
    terminal: str | None = None

    before = structured
    covered = apply_hypothesis_coverage(analysis, structured, assessment, label_tuple)
    if (
        covered.proposed_status is not before.proposed_status
        or covered.unanswered_part_ids != before.unanswered_part_ids
        or covered.claims != before.claims
    ):
        notes.append("claim_coverage_recomputed")
    structured = covered

    publishable = completeness_target_part_ids(
        analysis,
        publication,
        assessment,
        user_history_available=bool(user_history_allowlist(history_labels)),
    )
    missing = uncovered_publishable_part_ids(
        analysis,
        structured,
        assessment,
        publishable_part_ids=publishable,
    )
    if not missing:
        return _CompletenessPassResult(
            structured=structured,
            validation_ok=True,
            repaired=repaired,
            llm_calls_delta=0,
            missing_publishable_part_ids=(),
            notes=tuple(notes),
            terminal_branch=None,
        )

    notes.append("completeness_gap:" + ",".join(missing))
    if not repair_allowed(budget, spent=llm_calls, has_draft_claims=bool(structured.claims)):
        notes.append("completeness_repair_skipped_no_budget")
        return _CompletenessPassResult(
            structured=structured,
            validation_ok=True,
            repaired=repaired,
            llm_calls_delta=0,
            missing_publishable_part_ids=missing,
            notes=tuple(notes),
            terminal_branch="completeness_gap_no_repair",
        )

    ensure_deadline()
    try:
        repaired_answer = await verifier.repair(
            analysis,
            structured,
            labels=label_tuple,
            issues=(ValidationIssue(code=VALIDATION_MISSING_PUBLISHABLE_PART),),
            allowed_refs=label_allowlist(label_tuple),
            history_labels=tuple(history_labels),
        )
        llm_delta = 1
        repaired = True
        notes.append("completeness_repair_triggered")
        repaired_answer = strip_claims(repaired_answer)
    except (StructuredFailure, IndexValidationError):
        notes.append("completeness_repair_failed")
        return _CompletenessPassResult(
            structured=structured,
            validation_ok=True,
            repaired=repaired,
            llm_calls_delta=0,
            missing_publishable_part_ids=missing,
            notes=tuple(notes),
            terminal_branch="completeness_repair_failed",
        )

    validation = validate_structured_answer(
        repaired_answer,
        analysis=analysis,
        assessment=assessment,
        labels=label_tuple,
        generation_id=generation_id,
        history_labels=history_labels,
    )
    if not validation.ok:
        notes.append("completeness_repair_validation_failed")
        salvaged_repair = _salvage_valid_claims(
            repaired_answer,
            analysis=analysis,
            assessment=assessment,
            labels=label_tuple,
            generation_id=generation_id,
            history_labels=history_labels,
        )
        if salvaged_repair is not None and salvaged_repair.claims:
            notes.append("completeness_repair_salvaged")
            structured = apply_hypothesis_coverage(
                analysis, salvaged_repair, assessment, label_tuple
            )
            missing_after = uncovered_publishable_part_ids(
                analysis,
                structured,
                assessment,
                publishable_part_ids=publishable,
            )
            return _CompletenessPassResult(
                structured=structured,
                validation_ok=True,
                repaired=repaired,
                llm_calls_delta=llm_delta,
                missing_publishable_part_ids=missing_after,
                notes=tuple(notes),
                terminal_branch=(
                    "completeness_repair_partial"
                    if missing_after
                    else "completeness_repair_succeeded"
                ),
            )
        return _CompletenessPassResult(
            structured=covered,
            validation_ok=True,
            repaired=repaired,
            llm_calls_delta=llm_delta,
            missing_publishable_part_ids=missing,
            notes=tuple(notes),
            terminal_branch="completeness_repair_validation_failed",
        )

    structured = apply_hypothesis_coverage(analysis, repaired_answer, assessment, label_tuple)
    missing_after = uncovered_publishable_part_ids(
        analysis,
        structured,
        assessment,
        publishable_part_ids=publishable,
    )
    if missing_after:
        notes.append("completeness_gap_after_repair:" + ",".join(missing_after))
        terminal = "completeness_repair_partial"
    else:
        notes.append("completeness_repair_succeeded")
        terminal = "completeness_repair_succeeded"
    return _CompletenessPassResult(
        structured=structured,
        validation_ok=True,
        repaired=repaired,
        llm_calls_delta=llm_delta,
        missing_publishable_part_ids=missing_after,
        notes=tuple(notes),
        terminal_branch=terminal,
    )


def _salvage_valid_claims(
    structured: StructuredAnswer,
    *,
    analysis: QueryAnalysis,
    assessment: EvidenceAssessment,
    labels: tuple[EvidenceLabel, ...] | Sequence[EvidenceLabel],
    generation_id: UUID,
    history_labels: Sequence[HistoryLabel],
) -> StructuredAnswer | None:
    """Keep claims that pass deterministic validation alone; drop failing siblings.

    Fail-closed for unsupported content: if nothing remains valid, return None so
    the caller can ``_safe_status``. Never invents claims or publishes ASSISTANT-H.
    """
    label_tuple = tuple(labels)
    history_by_label = {label.label: label for label in history_labels}
    candidates = tuple(
        _coerce_user_history_claim_kind(claim, history_by_label) for claim in structured.claims
    )
    kept: list[AnswerClaim] = []
    for claim in candidates:
        if claim.claim_type == "absence":
            continue
        trial = _trial_answer_for_claims((claim,), analysis=analysis)
        result = validate_structured_answer(
            trial,
            analysis=analysis,
            assessment=assessment,
            labels=label_tuple,
            generation_id=generation_id,
            history_labels=history_labels,
        )
        if result.ok:
            kept.append(claim)
    if not kept:
        return None
    salvaged = _trial_answer_for_claims(tuple(kept), analysis=analysis)
    salvaged = apply_hypothesis_coverage(analysis, salvaged, assessment, label_tuple)
    result = validate_structured_answer(
        salvaged,
        analysis=analysis,
        assessment=assessment,
        labels=label_tuple,
        generation_id=generation_id,
        history_labels=history_labels,
    )
    if not result.ok or not salvaged.claims:
        return None
    return salvaged


# Request-scoped id for soft-ERROR structured logs (never placed on public DTO).
_ask_request_id: ContextVar[str | None] = ContextVar("ask_request_id", default=None)


def _llm_provider(settings: Settings) -> LlmProvider:
    """Build the OpenAI Responses adapter (API key is required in Settings)."""
    return OpenAILlmProvider(
        api_key=settings.openai_api_key.get_secret_value(),
        timeout_seconds=settings.openai_timeout_seconds,
    )


def _make_retrieval_service(
    *,
    settings: Settings,
    database: Database,
    index: QdrantIndexRepository,
    embeddings: DenseEmbeddingService,
) -> RetrievalService:
    """Build the shared retrieval service for direct and FULL paths."""
    return RetrievalService(
        lambda: UnitOfWork(database.sessions),
        index,
        embeddings,
        TiktokenTokenizer(),
        active_alias=settings.qdrant_active_alias,
        dense_prefetch=settings.retrieval_dense_prefetch,
        sparse_prefetch=settings.retrieval_sparse_prefetch,
        fused_limit=settings.retrieval_fused_limit,
        exact_dense=settings.retrieval_exact_dense,
        expand_neighbors=settings.retrieval_expand_neighbors,
        include_parent=settings.retrieval_include_parent,
        evidence_token_budget=settings.evidence_token_budget,
        query_cache=QueryEmbeddingLRU(
            max_size=settings.query_embedding_lru_size,
            ttl_seconds=settings.query_embedding_ttl_seconds,
        ),
        embedding_model=settings.embedding_model,
        embedding_dimensions=settings.embedding_dimensions,
    )


def _skip_full_llm_stages(recorder: LatencyRecorder) -> None:
    """Mark analysis/assessment/answer unused after a successful direct path."""
    for stage in (
        StageName.ANALYSIS,
        StageName.ASSESSMENT,
        StageName.ANSWER,
    ):
        if not recorder.has_stage(stage, occurrence=0):
            recorder.record_skipped(
                stage,
                reason_code=LatencyReasonCode.NOT_APPLICABLE,
                occurrence=0,
            )
    if not recorder.has_stage(StageName.RECOVERY_TOTAL):
        recorder.record_skipped(
            StageName.RECOVERY_TOTAL,
            reason_code=LatencyReasonCode.NOT_APPLICABLE,
        )
    if not recorder.has_stage(StageName.RETRIEVAL, occurrence=1):
        recorder.record_skipped(
            StageName.RETRIEVAL,
            reason_code=LatencyReasonCode.NOT_APPLICABLE,
            occurrence=1,
        )
    if not recorder.has_stage(StageName.ASSESSMENT, occurrence=1):
        recorder.record_skipped(
            StageName.ASSESSMENT,
            reason_code=LatencyReasonCode.NOT_APPLICABLE,
            occurrence=1,
        )


def clarification_question_for(analysis: QueryAnalysis) -> str:
    """Prefer the model's clarification_question over ambiguity tags or a generic fallback."""
    if analysis.clarification_question and analysis.clarification_question.strip():
        return analysis.clarification_question.strip()
    if analysis.ambiguities:
        return analysis.ambiguities[0]
    return CLARIFICATION_FALLBACK


@dataclass(frozen=True, slots=True)
class DraftClaimTrace:
    """Internal pre-validation claim snapshot (ids/text/part/refs only)."""

    claim_id: str
    part_id: str
    text: str
    evidence_refs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class QualityTrace:
    """Internal quality observability - never mapped to AskResponse or persistence."""

    analysis_dump: dict[str, Any] | None
    retrieval_hits: tuple[tuple[str, float], ...]
    assessment_summary: dict[str, Any] | None
    draft_claims: tuple[DraftClaimTrace, ...]
    draft_validation_codes: tuple[str, ...]
    verify_issue_codes: tuple[str, ...]
    final_status: str | None
    final_coverage: dict[str, Any] | None
    repaired: bool
    # Internal-only branch diagnostics (never public AskResponse fields).
    terminal_branch: str | None = None
    b1_active: bool | None = None
    b1_allowed_part_ids: tuple[str, ...] = ()
    answer_stage_ran: bool = False
    post_b1_claim_ids: tuple[str, ...] = ()
    missing_publishable_part_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AskResult:
    """Bundle the published answer with retrieval and assessment diagnostics."""

    answer: PublishedAnswer
    analysis: QueryAnalysis | None
    retrieval: RetrievalTrace | None
    assessment: EvidenceAssessment | None
    latency: LatencyTrace | None = None
    llm_call_metadata: tuple[ParseCallMetadata, ...] = ()
    quality_trace: QualityTrace | None = None


def _sink_for(
    stage: LlmCallStage,
    collector: list[ParseCallMetadata],
) -> ParseMetadataSink:
    """Stamp llm_stage on a copy before appending to the request-local list."""

    def _sink(metadata: ParseCallMetadata) -> None:
        """Append a stage-stamped copy; leave the provider object unchanged."""
        collector.append(replace(metadata, llm_stage=stage))

    return _sink


def _analysis_dump(analysis: QueryAnalysis | None) -> dict[str, Any] | None:
    """Serialize analysis schema fields without prompts."""
    if analysis is None:
        return None
    return analysis.model_dump(mode="json")


def _retrieval_hit_ids(retrieval: RetrievalTrace | None) -> tuple[tuple[str, float], ...]:
    """Collect packed hit ids and scores without excerpts."""
    if retrieval is None:
        return ()
    return tuple((str(item.hit.chunk_id), float(item.hit.score)) for item in retrieval.packed.items)


def _assessment_summary(
    assessment: EvidenceAssessment | None,
) -> dict[str, Any] | None:
    """Compact assessment fields without evidence excerpts."""
    if assessment is None:
        return None
    return {
        "need_recovery": assessment.need_recovery,
        "parts": [
            {
                "part_id": part.part_id,
                "support": part.support.value,
                "need_recovery": part.need_recovery,
                "selected_evidence_ids": list(part.selected_evidence_ids),
                "missing_conditions": list(part.missing_conditions),
            }
            for part in assessment.parts
        ],
    }


def _draft_claim_traces(structured: StructuredAnswer | None) -> tuple[DraftClaimTrace, ...]:
    """Capture pre-validation draft claims for internal quality artifacts."""
    if structured is None:
        return ()
    return tuple(
        DraftClaimTrace(
            claim_id=claim.claim_id,
            part_id=claim.part_id,
            text=claim.text,
            evidence_refs=tuple(claim.evidence_refs),
        )
        for claim in structured.claims
    )


def _coverage_dump(answer: PublishedAnswer) -> dict[str, Any]:
    """Serialize coverage summary for quality_trace."""
    coverage = answer.coverage
    return {
        "answered_parts": coverage.answered_parts,
        "total_parts": coverage.total_parts,
        "unanswered_part_ids": list(coverage.unanswered_part_ids),
    }


def _coerce_structured_failure(
    exc: StructuredFailure | IndexValidationError,
    *,
    stage: FailureStage,
) -> StructuredFailure:
    """Normalize typed and legacy failures for soft-ERROR publication."""
    if isinstance(exc, StructuredFailure):
        return exc
    return map_legacy_index_validation_message(str(exc), stage=stage)


def _soft_error_answer(
    *,
    failure: StructuredFailure,
    legacy_note: str,
    llm_calls: int,
    embedding_calls: int,
    unanswered_parts: tuple[str, ...] = (),
    total_parts: int = 0,
    assessment_skipped: bool = False,
    prior_notes: tuple[str, ...] = (),
    causing_exc: BaseException | None = None,
    analysis_attempts: int | None = None,
) -> PublishedAnswer:
    """Publish status=error with legacy opaque note plus safe typed metadata."""
    info = failure.info
    notes = (
        *prior_notes,
        legacy_note,
        f"failure:{info.reason.value}",
    )
    cause_exc = causing_exc if causing_exc is not None else failure
    log_fields: dict[str, object] = {
        "failure_stage": info.stage.value,
        "failure_reason_code": info.reason.value,
        "legacy_note": legacy_note,
        "exception_class": type(cause_exc).__name__,
        "cause": sanitize_exception_text(str(cause_exc)),
        "failure_retryable": info.retryable,
        "provider_attempts": info.provider_attempts,
        "provider_retries": info.provider_retries,
        "llm_calls": llm_calls,
    }
    if analysis_attempts is not None:
        log_fields["analysis_attempts"] = analysis_attempts
    if info.incomplete_reason is not None:
        log_fields["incomplete_reason"] = info.incomplete_reason
    # Mirror contract-retry notes already present on the published answer.
    for note in prior_notes:
        if isinstance(note, str) and note.startswith("analysis_contract_retry:"):
            log_fields["analysis_contract_retry"] = note.split(":", 1)[1]
            break
        if isinstance(note, str) and note.startswith("verifier_budget_recovery:"):
            log_fields["verifier_budget_recovery"] = note.split(":", 1)[1]
            break
    # Verifier/stage structure codes stay in cause/reason; expose reason for joins.
    if info.stage is FailureStage.VERIFIER:
        log_fields["verifier_failure_reason"] = info.reason.value
    # StructuredFailure string form is only the reason code; keep traceback for
    # unexpected / IndexValidationError causes in internal logs only.
    if not isinstance(cause_exc, StructuredFailure):
        log_fields["traceback"] = sanitize_exception_text(
            "".join(traceback.format_exception(cause_exc)),
        )
    emit_event(
        EVENT_ASK_SOFT_ERROR,
        request_id=_ask_request_id.get(),
        level=40,
        **log_fields,
    )
    return PublishedAnswer(
        status=AnswerStatus.ERROR,
        grounded=False,
        claims=(),
        unanswered_parts=unanswered_parts,
        clarification_question=None,
        coverage=CoverageSummary(
            answered_parts=0,
            total_parts=total_parts,
            unanswered_part_ids=unanswered_parts,
        ),
        llm_calls=llm_calls,
        embedding_calls=embedding_calls,
        assessment_skipped=assessment_skipped,
        trace_notes=notes,
        failure_stage=info.stage.value,
        failure_reason_code=info.reason.value,
        failure_retryable=info.retryable,
        provider_attempts=info.provider_attempts,
        provider_retries=info.provider_retries,
    )


def _publish(
    answer: StructuredAnswer,
    *,
    grounded: bool,
    labels: tuple[EvidenceLabel, ...],
    analysis: QueryAnalysis,
    llm_calls: int,
    embedding_calls: int,
    assessment_skipped: bool,
    repaired: bool,
    notes: tuple[str, ...] = (),
) -> PublishedAnswer:
    """Attach backend sources to claims for the published DTO."""
    by_label = {label.label: label for label in labels}
    published_claims: list[PublishedClaim] = []
    for claim in answer.claims:
        sources: list[PublishedSource] = []
        history_refs: list[str] = []
        for ref in claim.evidence_refs:
            label = by_label.get(ref)
            if label is None:
                if ref.startswith("H") and ref[1:].isdigit():
                    history_refs.append(ref)
                continue
            sources.append(
                PublishedSource(
                    label=label.label,
                    excerpt=label.excerpt,
                    url=label.url,
                    document_id=label.document_id,
                    section_anchor=label.section_anchor,
                    start_offset=label.start_offset,
                    end_offset=label.end_offset,
                    generation_id=label.generation_id,
                    content_hash=label.content_hash,
                )
            )
        published_claims.append(
            PublishedClaim(
                claim_id=claim.claim_id,
                part_id=claim.part_id,
                text=claim.text,
                claim_type=claim.claim_type,
                evidence_kind=claim.evidence_kind,
                risk_tags=claim.risk_tags,
                sources=tuple(sources),
                history_refs=tuple(history_refs),
            )
        )
    total_parts = len(analysis.parts)
    unanswered = tuple(answer.unanswered_part_ids)
    answered_parts = max(0, total_parts - len(unanswered))
    return PublishedAnswer(
        status=answer.proposed_status,
        grounded=grounded,
        claims=tuple(published_claims),
        unanswered_parts=unanswered,
        clarification_question=answer.clarification_question,
        coverage=CoverageSummary(
            answered_parts=answered_parts,
            total_parts=total_parts,
            unanswered_part_ids=unanswered,
        ),
        evidence_labels=labels,
        llm_calls=llm_calls,
        embedding_calls=embedding_calls,
        assessment_skipped=assessment_skipped,
        repaired=repaired,
        trace_notes=notes,
    )


def _safe_status(
    analysis: QueryAnalysis,
    assessment: EvidenceAssessment,
    *,
    labels: Mapping[str, EvidenceLabel] | None = None,
) -> StructuredAnswer:
    """Build a safe non-grounded outcome when repair cannot publish."""
    from app.validation.statuses import coverage_unanswered, resolve_business_status

    unanswered = coverage_unanswered(analysis, assessment)
    status = resolve_business_status(analysis, assessment, labels=labels)
    # Safe path never invents claims; answered without claims is not publishable.
    if status is AnswerStatus.ANSWERED:
        status = AnswerStatus.ABSTAINED
        unanswered = unanswered or tuple(part.part_id for part in analysis.parts)
    elif status is AnswerStatus.PARTIAL and not unanswered:
        status = AnswerStatus.ABSTAINED
        unanswered = tuple(part.part_id for part in analysis.parts)
    clarification = (
        analysis.clarification_question if status is AnswerStatus.CLARIFICATION else None
    )
    return StructuredAnswer(
        proposed_status=status,
        claims=(),
        unanswered_part_ids=unanswered or tuple(part.part_id for part in analysis.parts),
        clarification_question=clarification,
        conflicting_evidence_ids=(),
        answer_structure="claims",
    )


def _attach_latency(
    result: AskResult,
    recorder: LatencyRecorder,
    *,
    llm_call_metadata: tuple[ParseCallMetadata, ...] | None = None,
    quality_trace: QualityTrace | None = None,
) -> AskResult:
    """Attach a frozen latency snapshot and request-local LLM/quality observability."""
    trace = recorder.freeze()
    answer = result.answer
    if answer.latency is not trace:
        answer = answer.model_copy(update={"latency": trace})
    meta = llm_call_metadata if llm_call_metadata is not None else result.llm_call_metadata
    qt = quality_trace if quality_trace is not None else result.quality_trace
    if (
        result.latency is trace
        and result.answer is answer
        and result.llm_call_metadata is meta
        and result.quality_trace is qt
    ):
        return result
    return AskResult(
        answer=answer,
        analysis=result.analysis,
        retrieval=result.retrieval,
        assessment=result.assessment,
        latency=trace,
        llm_call_metadata=meta,
        quality_trace=qt,
    )


def _append_repair_trigger_notes(
    notes: list[str],
    *,
    validation_codes: tuple[str, ...],
    verify_codes: tuple[str, ...],
) -> None:
    """Record content-free repair trigger codes (no excerpts or claim text)."""
    notes.append("repair_attempted")
    for raw in dict.fromkeys(validation_codes):
        code = normalize_validation_code(raw)
        if code is not None:
            notes.append(f"validation:{code}")
    for raw in dict.fromkeys(verify_codes):
        notes.append(f"verify:{normalize_verify_code(raw).value}")


def _merge_verify_issues(
    validation: ValidationResult,
    verify_codes: Sequence[str],
) -> ValidationResult:
    """Fail-closed: any verifier issue codes force validation not-ok for repair/publish."""
    codes = tuple(dict.fromkeys(code for code in verify_codes if code))
    if not codes:
        return validation
    merged = tuple(dict.fromkeys([*(issue.code for issue in validation.issues), *codes]))
    return ValidationResult(
        ok=False,
        issues=tuple(ValidationIssue(code=code) for code in merged),
        grounded=False,
    )


def _validation_has_semantic_verifier_issues(validation: ValidationResult) -> bool:
    """Return whether validation carries semantic verifier codes (not deterministic ones).

    Structurally valid sibling/related claims can pass deterministic salvage while
    still being unsupported. Verifier codes must fail-closed to ``_safe_status``.
    """
    semantic = {code.value for code in VerifierIssueCode}
    return any(issue.code in semantic for issue in validation.issues)


def _verifier_attempt_count(verifier: VerificationService) -> int:
    """Return the attempt count recorded on the last verify call."""
    return max(1, int(getattr(verifier, "verifier_attempts", 1) or 1))


def _append_verifier_budget_notes(notes: list[str], verifier: VerificationService) -> int:
    """Append budget-recovery notes when present; return attempt count for llm_calls."""
    attempts = _verifier_attempt_count(verifier)
    if getattr(verifier, "verifier_budget_recovery", False):
        notes.append("verifier_budget_recovery:max_output_tokens")
        notes.append(f"verifier_attempts:{attempts}")
    return attempts


async def _post_repair_verify_gate(
    *,
    verifier: VerificationService,
    analysis: QueryAnalysis,
    structured: StructuredAnswer,
    labels: tuple[EvidenceLabel, ...],
    history_labels: tuple[HistoryLabel, ...],
    recorder: LatencyRecorder,
    notes: list[str],
    validation: ValidationResult,
) -> tuple[ValidationResult, tuple[str, ...], int]:
    """Semantic gate after successful repair validation; remaining issues → not-ok.

    Does not spend a second repair budget. Callers must route not-ok into
    ``_safe_status`` (skip claim salvage) rather than publishing answered
    related framing that deterministic validators alone would keep.
    """
    ensure_deadline()
    verify_codes: tuple[str, ...] = ()
    with recorder.span(StageName.VERIFICATION, occurrence=1) as verify_span:
        try:
            verified = await verifier.verify(
                analysis,
                structured,
                labels,
                history_labels=history_labels,
            )
        except (StructuredFailure, IndexValidationError) as exc:
            failure = _coerce_structured_failure(exc, stage=FailureStage.VERIFIER)
            verify_span.fail(failure.info.reason)
            llm_delta = _append_verifier_budget_notes(notes, verifier)
            verify_span.set_llm_delta(llm_delta)
            notes.append("post_repair_verify_failed")
            notes.append(f"verify:{normalize_verify_code('unclassified').value}")
            return (
                _merge_verify_issues(validation, ("unclassified",)),
                ("unclassified",),
                llm_delta,
            )
        llm_delta = _append_verifier_budget_notes(notes, verifier)
        verify_span.set_llm_delta(llm_delta)
        if verified is not None and verified.issues:
            verify_codes = tuple(dict.fromkeys(issue.code for issue in verified.issues))
            for code in verify_codes:
                notes.append(f"verify:{normalize_verify_code(code).value}")
            notes.append("post_repair_verify_failed")
            validation = _merge_verify_issues(validation, verify_codes)
    return validation, verify_codes, llm_delta


async def ask(
    question: str,
    *,
    corpus_name: str,
    settings: Settings,
    database: Database,
    index: QdrantIndexRepository,
    embeddings: DenseEmbeddingService,
    mode: SearchMode = SearchMode.HYBRID,
    expand: bool = True,
    is_follow_up: bool = False,
    message_count: int = 1,
    memory_block: str | None = None,
    history_labels: tuple[HistoryLabel, ...] = (),
    answer_language: str | None = None,
    prior_llm_calls: int = 0,
    latency: LatencyRecorder | None = None,
    request_id: str | None = None,
) -> AskResult:
    """Run the retrieval and answer pipeline without HTTP adapters."""
    owns_recorder = latency is None
    recorder = latency if latency is not None else LatencyRecorder()
    llm = _llm_provider(settings)
    llm_calls = max(0, prior_llm_calls)
    embedding_calls = 0
    notes: list[str] = []
    outcome: AskResult | None = None
    llm_call_metadata: list[ParseCallMetadata] = []
    draft_structured: StructuredAnswer | None = None
    draft_validation_codes: tuple[str, ...] = ()
    verify_issue_codes: tuple[str, ...] = ()
    terminal_branch: str | None = None
    b1_active_flag: bool | None = None
    b1_allowed_part_ids: tuple[str, ...] = ()
    answer_stage_ran = False
    post_b1_claim_ids: tuple[str, ...] = ()
    missing_publishable_part_ids: tuple[str, ...] = ()
    pipeline_start_ns = recorder.now_ns()
    request_token = _ask_request_id.set(request_id)
    try:
        # DG handles referent_resolution=ambiguous itself; no EN-anaphor pre-skip.
        if settings.direct_grounded_route == "on":
            retrieval_service = _make_retrieval_service(
                settings=settings,
                database=database,
                index=index,
                embeddings=embeddings,
            )
            ensure_deadline()
            with recorder.span(StageName.RETRIEVAL, occurrence=0) as retrieval_span:
                try:
                    retrieval = await retrieval_service.retrieve(
                        question,
                        corpus_name=corpus_name,
                        mode=mode,
                        expand=expand,
                    )
                except (StructuredFailure, IndexValidationError) as exc:
                    failure = _coerce_structured_failure(exc, stage=FailureStage.RETRIEVAL)
                    retrieval_span.fail(failure.info.reason)
                    notes.append("direct_grounded_fallback:retrieval_error")
                    retrieval = None
            if retrieval is not None:
                embedding_calls += retrieval.provider_embedding_calls
                if not retrieval.packed.items:
                    notes.append("direct_grounded_fallback:empty_pack")
                    if not recorder.has_stage(StageName.DIRECT_GROUNDED):
                        recorder.record_skipped(
                            StageName.DIRECT_GROUNDED,
                            reason_code=LatencyReasonCode.NOT_APPLICABLE,
                        )
                else:
                    labels = assign_labels(retrieval.packed)
                    effort = select_direct_effort(
                        question=question,
                        is_follow_up=is_follow_up,
                        message_count=message_count,
                    )
                    direct = DirectGroundedService(
                        llm,
                        model=settings.active_openai_model,
                        max_output_tokens=settings.direct_grounded_max_output_tokens,
                        on_metadata=_sink_for(LlmCallStage.direct_grounded, llm_call_metadata),
                    )
                    raw_direct = None
                    ensure_deadline()
                    with recorder.span(StageName.DIRECT_GROUNDED) as direct_span:
                        try:
                            raw_direct = await direct.generate(
                                question,
                                labels=labels,
                                effort=effort,
                                memory_block=memory_block,
                            )
                            llm_calls += 1
                            direct_span.set_llm_delta(1)
                        except (StructuredFailure, IndexValidationError) as exc:
                            failure = _coerce_structured_failure(exc, stage=FailureStage.ANSWER)
                            direct_span.fail(failure.info.reason)
                            notes.append(
                                "direct_grounded_fallback:provider:" + failure.info.reason.value
                            )
                            raw_direct = None
                    if raw_direct is not None:
                        if answer_language and answer_language != "auto":
                            raw_direct = raw_direct.model_copy(
                                update={"answer_language": answer_language}
                            )
                        decision = candidate_is_publishable(
                            raw_direct,
                            question=question,
                            labels=labels,
                            generation_id=retrieval.generation_id,
                            reasoning_effort=effort,
                            history_labels=history_labels,
                            is_follow_up=is_follow_up,
                        )
                        if decision.publishable is None:
                            notes.append(
                                "direct_grounded_fallback:" + (decision.reject_reason or "rejected")
                            )
                        else:
                            candidate = decision.publishable
                            analysis = candidate.analysis
                            assessment = candidate.assessment
                            structured = candidate.structured
                            draft_structured = structured
                            notes.append("direct_grounded")
                            _skip_full_llm_stages(recorder)
                            if candidate.early_exit:
                                with recorder.span(StageName.COVERAGE_STATUS):
                                    published = _publish(
                                        structured,
                                        grounded=False,
                                        labels=(),
                                        analysis=analysis,
                                        llm_calls=llm_calls,
                                        embedding_calls=embedding_calls,
                                        assessment_skipped=True,
                                        repaired=False,
                                        notes=tuple(notes),
                                    )
                                for stage in (
                                    StageName.STRUCTURED_VALIDATION,
                                    StageName.VERIFICATION,
                                    StageName.REPAIR,
                                ):
                                    recorder.record_skipped(
                                        stage,
                                        reason_code=LatencyReasonCode.EARLY_EXIT,
                                        occurrence=0,
                                    )
                                outcome = AskResult(
                                    answer=published,
                                    analysis=analysis,
                                    retrieval=retrieval,
                                    assessment=None,
                                )
                            elif candidate.b1_early_abstain:
                                with recorder.span(StageName.COVERAGE_STATUS):
                                    published = _publish(
                                        structured,
                                        grounded=False,
                                        labels=candidate.labels,
                                        analysis=analysis,
                                        llm_calls=llm_calls,
                                        embedding_calls=embedding_calls,
                                        assessment_skipped=False,
                                        repaired=False,
                                        notes=tuple(
                                            [
                                                *notes,
                                                "b1_early_abstain_no_publishable",
                                            ]
                                        ),
                                    )
                                for stage in (
                                    StageName.STRUCTURED_VALIDATION,
                                    StageName.VERIFICATION,
                                    StageName.REPAIR,
                                ):
                                    recorder.record_skipped(
                                        stage,
                                        reason_code=LatencyReasonCode.EARLY_EXIT,
                                        occurrence=0,
                                    )
                                outcome = AskResult(
                                    answer=published,
                                    analysis=analysis,
                                    retrieval=retrieval,
                                    assessment=assessment,
                                )
                            else:
                                assert assessment is not None
                                assert candidate.validation is not None
                                validation = candidate.validation
                                b1_active_flag = candidate.publication.b1_active
                                b1_allowed_part_ids = tuple(
                                    sorted(candidate.publication.allowed_part_ids)
                                )
                                draft_validation_codes = tuple(
                                    dict.fromkeys(issue.code for issue in validation.issues)
                                )
                                with recorder.span(StageName.STRUCTURED_VALIDATION, occurrence=0):
                                    pass
                                label_map = {label.label: label for label in candidate.labels}
                                budget = select_call_budget(
                                    TurnSignals(
                                        question_chars=len(question.strip()),
                                        message_count=message_count,
                                        is_follow_up=is_follow_up,
                                        part_count=len(analysis.parts),
                                        ambiguity_count=len(analysis.ambiguities),
                                        risk_tag_count=len(analysis.risk_tags),
                                        source_mode=analysis.source_mode.value,
                                    ),
                                    analysis_effort=effort,
                                )
                                verifier = VerificationService(
                                    llm,
                                    model=settings.active_openai_model,
                                    verifier_max_output_tokens=(
                                        settings.verifier_max_output_tokens
                                    ),
                                    repair_max_output_tokens=(settings.repair_max_output_tokens),
                                    on_metadata_verify=_sink_for(
                                        LlmCallStage.verification, llm_call_metadata
                                    ),
                                    on_metadata_repair=_sink_for(
                                        LlmCallStage.repair, llm_call_metadata
                                    ),
                                )
                                repaired = False
                                verify_issue_codes = ()
                                repair_issue_codes = list(draft_validation_codes)
                                ensure_deadline()
                                with recorder.span(StageName.VERIFICATION) as verify_span:
                                    try:
                                        verified = await verifier.verify(
                                            analysis,
                                            structured,
                                            candidate.labels,
                                            history_labels=history_labels,
                                        )
                                    except (
                                        StructuredFailure,
                                        IndexValidationError,
                                    ) as exc:
                                        failure = _coerce_structured_failure(
                                            exc, stage=FailureStage.VERIFIER
                                        )
                                        verify_span.fail(failure.info.reason)
                                        v_attempts = _append_verifier_budget_notes(
                                            notes, verifier
                                        )
                                        llm_calls += v_attempts
                                        verify_span.set_llm_delta(v_attempts)
                                        unanswered = tuple(part.part_id for part in analysis.parts)
                                        published = _soft_error_answer(
                                            failure=failure,
                                            causing_exc=exc,
                                            legacy_note="verifier_error",
                                            llm_calls=llm_calls,
                                            embedding_calls=embedding_calls,
                                            unanswered_parts=unanswered,
                                            total_parts=len(analysis.parts),
                                            prior_notes=tuple(notes),
                                        )
                                        outcome = AskResult(
                                            answer=published,
                                            analysis=analysis,
                                            retrieval=retrieval,
                                            assessment=assessment,
                                        )
                                        verified = None
                                    else:
                                        if verified is not None:
                                            v_attempts = _append_verifier_budget_notes(
                                                notes, verifier
                                            )
                                            llm_calls += v_attempts
                                            verify_span.set_llm_delta(v_attempts)
                                            if verified.issues:
                                                verify_issue_codes = tuple(
                                                    dict.fromkeys(
                                                        issue.code for issue in verified.issues
                                                    )
                                                )
                                                repair_issue_codes.extend(verify_issue_codes)
                                                validation = _merge_verify_issues(
                                                    validation, verify_issue_codes
                                                )
                                if outcome is None:
                                    draft_claim_count = len(structured.claims)
                                    if not validation.ok and repair_allowed(
                                        budget,
                                        spent=llm_calls,
                                        has_draft_claims=draft_claim_count > 0,
                                    ):
                                        if remaining_calls(budget, spent=llm_calls) < 1:
                                            notes.append("repair_budget_floor")
                                        _append_repair_trigger_notes(
                                            notes,
                                            validation_codes=draft_validation_codes,
                                            verify_codes=verify_issue_codes,
                                        )
                                        ensure_deadline()
                                        with recorder.span(StageName.REPAIR) as repair_span:
                                            try:
                                                structured = await verifier.repair(
                                                    analysis,
                                                    structured,
                                                    labels=candidate.labels,
                                                    issues=tuple(
                                                        ValidationIssue(code=code)
                                                        for code in repair_issue_codes
                                                    )
                                                    or validation.issues,
                                                    allowed_refs=label_allowlist(candidate.labels),
                                                    history_labels=history_labels,
                                                )
                                                llm_calls += 1
                                                repair_span.set_llm_delta(1)
                                                repaired = True
                                            except (
                                                StructuredFailure,
                                                IndexValidationError,
                                            ) as exc:
                                                failure = _coerce_structured_failure(
                                                    exc, stage=FailureStage.REPAIR
                                                )
                                                repair_span.fail(failure.info.reason)
                                                notes.append("failure:" + failure.info.reason.value)
                                                notes.append("repair_failed")
                                                structured = _safe_status(
                                                    analysis,
                                                    assessment,
                                                    labels=label_map,
                                                )
                                        with recorder.span(
                                            StageName.STRUCTURED_VALIDATION,
                                            occurrence=1,
                                        ) as repair_validation_span:
                                            validation = validate_structured_answer(
                                                structured,
                                                analysis=analysis,
                                                assessment=assessment,
                                                labels=candidate.labels,
                                                generation_id=retrieval.generation_id,
                                                history_labels=history_labels,
                                            )
                                            if not validation.ok:
                                                repair_validation_span.fail(
                                                    LatencyReasonCode.VALIDATION_FAILED
                                                )
                                        if repaired and validation.ok:
                                            (
                                                validation,
                                                post_codes,
                                                post_delta,
                                            ) = await _post_repair_verify_gate(
                                                verifier=verifier,
                                                analysis=analysis,
                                                structured=structured,
                                                labels=candidate.labels,
                                                history_labels=history_labels,
                                                recorder=recorder,
                                                notes=notes,
                                                validation=validation,
                                            )
                                            llm_calls += post_delta
                                            if post_codes:
                                                verify_issue_codes = tuple(
                                                    dict.fromkeys(
                                                        [*verify_issue_codes, *post_codes]
                                                    )
                                                )
                                        elif repaired and not validation.ok:
                                            notes.append("repair_failed")
                                            # Keep draft/post verify codes on the failed
                                            # repair validation so salvage cannot republish
                                            # semantically unsupported siblings.
                                            if verify_issue_codes:
                                                validation = _merge_verify_issues(
                                                    validation, verify_issue_codes
                                                )
                                    elif not validation.ok:
                                        notes.append("repair_skipped_no_budget")
                                        recorder.record_skipped(
                                            StageName.REPAIR,
                                            reason_code=LatencyReasonCode.NOT_APPLICABLE,
                                        )
                                    else:
                                        recorder.record_skipped(
                                            StageName.REPAIR,
                                            reason_code=LatencyReasonCode.NOT_APPLICABLE,
                                        )
                                    with recorder.span(StageName.COVERAGE_STATUS):
                                        if not validation.ok:
                                            notes.extend(
                                                f"validation:{issue.code}"
                                                for issue in validation.issues
                                            )
                                            # Semantic verifier failures must not salvage:
                                            # structurally valid sibling claims stay unsupported.
                                            if _validation_has_semantic_verifier_issues(
                                                validation
                                            ):
                                                salvaged = None
                                            else:
                                                salvaged = _salvage_valid_claims(
                                                    structured,
                                                    analysis=analysis,
                                                    assessment=assessment,
                                                    labels=candidate.labels,
                                                    generation_id=retrieval.generation_id,
                                                    history_labels=history_labels,
                                                )
                                            if salvaged is not None:
                                                structured = salvaged
                                                notes.append("validation_salvaged_partial")
                                                terminal_branch = "validation_salvaged_partial"
                                                post_b1_claim_ids = tuple(
                                                    claim.claim_id for claim in structured.claims
                                                )
                                                repair = _coverage_with_optional_completeness_repair
                                                completeness = await repair(
                                                    structured=structured,
                                                    analysis=analysis,
                                                    assessment=assessment,
                                                    labels=candidate.labels,
                                                    generation_id=retrieval.generation_id,
                                                    history_labels=history_labels,
                                                    publication=candidate.publication,
                                                    verifier=verifier,
                                                    budget=budget,
                                                    llm_calls=llm_calls,
                                                    already_repaired=repaired,
                                                    strip_claims=lambda answer: answer,
                                                )
                                                structured = completeness.structured
                                                llm_calls += completeness.llm_calls_delta
                                                repaired = completeness.repaired
                                                notes.extend(completeness.notes)
                                                missing_publishable_part_ids = (
                                                    completeness.missing_publishable_part_ids
                                                )
                                                if completeness.terminal_branch is not None:
                                                    terminal_branch = completeness.terminal_branch
                                                post_b1_claim_ids = tuple(
                                                    claim.claim_id for claim in structured.claims
                                                )
                                                grounded = grounded_allowed(
                                                    structured.proposed_status,
                                                    has_claims=bool(structured.claims),
                                                    claims=structured.claims,
                                                )
                                            else:
                                                structured = _safe_status(
                                                    analysis,
                                                    assessment,
                                                    labels=label_map,
                                                )
                                                grounded = False
                                                notes.append("validation_failed_safe_status")
                                                terminal_branch = "validation_failed_safe_status"
                                                post_b1_claim_ids = ()
                                        else:
                                            post_b1_claim_ids = tuple(
                                                claim.claim_id for claim in structured.claims
                                            )
                                            completeness = (
                                                await _coverage_with_optional_completeness_repair(
                                                    structured=structured,
                                                    analysis=analysis,
                                                    assessment=assessment,
                                                    labels=candidate.labels,
                                                    generation_id=retrieval.generation_id,
                                                    history_labels=history_labels,
                                                    publication=candidate.publication,
                                                    verifier=verifier,
                                                    budget=budget,
                                                    llm_calls=llm_calls,
                                                    already_repaired=repaired,
                                                    strip_claims=lambda answer: answer,
                                                )
                                            )
                                            structured = completeness.structured
                                            llm_calls += completeness.llm_calls_delta
                                            repaired = completeness.repaired
                                            notes.extend(completeness.notes)
                                            missing_publishable_part_ids = (
                                                completeness.missing_publishable_part_ids
                                            )
                                            if completeness.terminal_branch is not None:
                                                terminal_branch = completeness.terminal_branch
                                            grounded = grounded_allowed(
                                                structured.proposed_status,
                                                has_claims=bool(structured.claims),
                                                claims=structured.claims,
                                            )
                                            if repaired and "completeness_repair" not in "".join(
                                                completeness.notes
                                            ):
                                                notes.append("repair_succeeded")
                                        published = _publish(
                                            structured,
                                            grounded=grounded,
                                            labels=candidate.labels,
                                            analysis=analysis,
                                            llm_calls=llm_calls,
                                            embedding_calls=embedding_calls,
                                            assessment_skipped=False,
                                            repaired=repaired,
                                            notes=tuple(notes),
                                        )
                                    outcome = AskResult(
                                        answer=published,
                                        analysis=analysis,
                                        retrieval=retrieval,
                                        assessment=assessment,
                                    )

        if outcome is None:
            if not recorder.has_stage(StageName.DIRECT_GROUNDED):
                recorder.record_skipped(
                    StageName.DIRECT_GROUNDED,
                    reason_code=LatencyReasonCode.NOT_APPLICABLE,
                )
            analyzer = QueryAnalysisService(
                llm,
                model=settings.active_openai_model,
                max_output_tokens=settings.analysis_max_output_tokens,
                on_metadata=_sink_for(LlmCallStage.analysis, llm_call_metadata),
            )
            ensure_deadline()
            with recorder.span(StageName.ANALYSIS) as analysis_span:
                try:
                    prior_spent = llm_calls
                    analysis, budget = await analyzer.analyze(
                        question,
                        is_follow_up=is_follow_up,
                        message_count=message_count,
                        memory_block=memory_block,
                    )
                    budget = with_prior_spend(budget, prior_spent=prior_spent)
                    attempts = max(1, int(getattr(analyzer, "analysis_attempts", 1) or 1))
                    llm_calls += attempts
                    analysis_span.set_llm_delta(attempts)
                    retry_code = getattr(analyzer, "analysis_retry_code", None)
                    if retry_code is not None:
                        notes.append(f"analysis_contract_retry:{retry_code}")
                        notes.append(f"analysis_attempts:{attempts}")
                    if answer_language and answer_language != "auto":
                        analysis = analysis.model_copy(update={"answer_language": answer_language})
                    analysis = apply_force_clarify(
                        analysis,
                        question=question,
                        history_labels=history_labels,
                    )
                except (StructuredFailure, IndexValidationError) as exc:
                    from app.understanding.codes import AnalysisStructureCode

                    failure = _coerce_structured_failure(exc, stage=FailureStage.ANALYSIS)
                    analysis_span.fail(failure.info.reason)
                    attempts = max(1, int(getattr(analyzer, "analysis_attempts", 1) or 1))
                    llm_calls += attempts
                    analysis_span.set_llm_delta(attempts)
                    retry_code = getattr(analyzer, "analysis_retry_code", None)
                    notes.append(f"analysis_attempts:{attempts}")
                    if retry_code is not None:
                        notes.append(f"analysis_contract_retry:{retry_code}")
                    structure_code = str(exc) if isinstance(exc, IndexValidationError) else ""
                    structure_terminal = structure_code in {
                        code.value for code in AnalysisStructureCode
                    }
                    if structure_terminal:
                        # Fail closed without looping: analysis structure contract
                        # failures after bounded retry are non-publishing terminals,
                        # not technical ERROR. Distinct note avoids claiming corpus
                        # absence when the failure is structural.
                        note = (
                            "analysis_empty_parts_abstain"
                            if structure_code
                            == AnalysisStructureCode.EMPTY_PARTS_INVALID.value
                            else f"analysis_structure_abstain:{structure_code}"
                        )
                        structured = StructuredAnswer(
                            proposed_status=AnswerStatus.ABSTAINED,
                            claims=(),
                            unanswered_part_ids=(),
                        )
                        with recorder.span(StageName.COVERAGE_STATUS):
                            published = _publish(
                                structured,
                                grounded=False,
                                labels=(),
                                analysis=QueryAnalysis(
                                    resolved_question=question.strip() or "question",
                                    detected_language="en",
                                    answer_language=(
                                        answer_language
                                        if answer_language and answer_language != "auto"
                                        else "en"
                                    ),
                                    source_mode=SourceMode.KNOWLEDGE,
                                    goals=(),
                                    parts=(),
                                ),
                                llm_calls=llm_calls,
                                embedding_calls=0,
                                assessment_skipped=True,
                                repaired=False,
                                notes=tuple(notes)
                                + (
                                    note,
                                    f"failure:{failure.info.reason.value}",
                                ),
                            )
                        outcome = AskResult(
                            answer=published,
                            analysis=None,
                            retrieval=None,
                            assessment=None,
                        )
                    else:
                        empty = _soft_error_answer(
                            failure=failure,
                            causing_exc=exc,
                            legacy_note="analysis_provider_error",
                            llm_calls=llm_calls,
                            embedding_calls=0,
                            prior_notes=tuple(notes),
                            analysis_attempts=attempts,
                        )
                        outcome = AskResult(
                            answer=empty,
                            analysis=None,
                            retrieval=None,
                            assessment=None,
                        )
            if outcome is not None:
                recorder.skip_pipeline_leaves(reason_code=LatencyReasonCode.EARLY_EXIT)
            elif (
                analysis.source_mode is SourceMode.INTERACTION or analysis.topic_action == "clarify"
            ):
                status = (
                    AnswerStatus.CLARIFICATION
                    if analysis.topic_action == "clarify"
                    else AnswerStatus.INTERACTION
                )
                structured = StructuredAnswer(
                    proposed_status=status,
                    claims=(),
                    unanswered_part_ids=(),
                    clarification_question=(
                        clarification_question_for(analysis)
                        if status is AnswerStatus.CLARIFICATION
                        else None
                    ),
                )
                early_notes = tuple(notes) + ("skip_retrieval",) if notes else ("skip_retrieval",)
                with recorder.span(StageName.COVERAGE_STATUS):
                    published = _publish(
                        structured,
                        grounded=False,
                        labels=(),
                        analysis=analysis,
                        llm_calls=llm_calls,
                        embedding_calls=embedding_calls,
                        assessment_skipped=True,
                        repaired=False,
                        notes=early_notes,
                    )
                for stage in (
                    StageName.RETRIEVAL,
                    StageName.ASSESSMENT,
                    StageName.ANSWER,
                    StageName.STRUCTURED_VALIDATION,
                    StageName.VERIFICATION,
                    StageName.REPAIR,
                ):
                    if not recorder.has_stage(stage, occurrence=0):
                        recorder.record_skipped(
                            stage,
                            reason_code=LatencyReasonCode.EARLY_EXIT,
                            occurrence=0,
                        )
                if not recorder.has_stage(StageName.RECOVERY_TOTAL):
                    recorder.record_skipped(
                        StageName.RECOVERY_TOTAL,
                        reason_code=LatencyReasonCode.NOT_APPLICABLE,
                    )
                if not recorder.has_stage(StageName.RETRIEVAL, occurrence=1):
                    recorder.record_skipped(
                        StageName.RETRIEVAL,
                        reason_code=LatencyReasonCode.NOT_APPLICABLE,
                        occurrence=1,
                    )
                if not recorder.has_stage(StageName.ASSESSMENT, occurrence=1):
                    recorder.record_skipped(
                        StageName.ASSESSMENT,
                        reason_code=LatencyReasonCode.NOT_APPLICABLE,
                        occurrence=1,
                    )
                outcome = AskResult(
                    answer=published,
                    analysis=analysis,
                    retrieval=None,
                    assessment=None,
                )
            else:
                retrieval_service = _make_retrieval_service(
                    settings=settings,
                    database=database,
                    index=index,
                    embeddings=embeddings,
                )
                # After a failed direct attempt, occurrence 0 is already used.
                full_retrieval_occ = (
                    1 if recorder.has_stage(StageName.RETRIEVAL, occurrence=0) else 0
                )
                recovery_retrieval_occ = full_retrieval_occ + 1

                with recorder.span(
                    StageName.RETRIEVAL, occurrence=full_retrieval_occ
                ) as retrieval_span:
                    try:
                        retrieval = await retrieval_service.retrieve_parts(
                            question,
                            analysis.parts,
                            corpus_name=corpus_name,
                            mode=mode,
                            expand=expand,
                        )
                    except (StructuredFailure, IndexValidationError) as exc:
                        failure = _coerce_structured_failure(exc, stage=FailureStage.RETRIEVAL)
                        retrieval_span.fail(failure.info.reason)
                        unanswered = tuple(part.part_id for part in analysis.parts)
                        published = _soft_error_answer(
                            failure=failure,
                            causing_exc=exc,
                            legacy_note="retrieval_error",
                            llm_calls=llm_calls,
                            embedding_calls=0,
                            unanswered_parts=unanswered,
                            total_parts=len(analysis.parts),
                        )
                        outcome = AskResult(
                            answer=published,
                            analysis=analysis,
                            retrieval=None,
                            assessment=None,
                        )
                if outcome is not None:
                    recorder.skip_pipeline_leaves(reason_code=LatencyReasonCode.EARLY_EXIT)
                else:
                    assert retrieval is not None
                    embedding_calls += retrieval.provider_embedding_calls
                    tokenizer = TiktokenTokenizer()
                    assessor = EvidenceAssessmentService(
                        llm,
                        model=settings.active_openai_model,
                        max_output_tokens=settings.assessment_max_output_tokens,
                        token_budget=settings.assessment_token_budget,
                        tokenizer=tokenizer,
                        on_metadata=_sink_for(LlmCallStage.assessment, llm_call_metadata),
                    )

                    spent = llm_calls
                    assessment_skipped = False
                    assessment = None
                    ensure_deadline()
                    with recorder.span(StageName.ASSESSMENT, occurrence=0) as assessment_span:
                        try:
                            assessment, assessment_pack = await assessor.assess(
                                analysis,
                                retrieval.packed,
                            )
                            if assessment is not None:
                                assessment_span.set_llm_delta(1)
                        except (StructuredFailure, IndexValidationError) as exc:
                            failure = _coerce_structured_failure(exc, stage=FailureStage.ASSESSMENT)
                            assessment_span.fail(failure.info.reason)
                            unanswered = tuple(part.part_id for part in analysis.parts)
                            published = _soft_error_answer(
                                failure=failure,
                                causing_exc=exc,
                                legacy_note="assessment_error",
                                llm_calls=llm_calls,
                                embedding_calls=embedding_calls,
                                unanswered_parts=unanswered,
                                total_parts=len(analysis.parts),
                            )
                            outcome = AskResult(
                                answer=published,
                                analysis=analysis,
                                retrieval=retrieval,
                                assessment=None,
                            )
                    if outcome is not None:
                        recorder.skip_pipeline_leaves(reason_code=LatencyReasonCode.EARLY_EXIT)
                    else:
                        if assessment is None:
                            assessment_skipped = True
                            assessment = default_supports_assessment(analysis, retrieval.packed)
                            assessment_pack = retrieval.packed
                            notes.append("assessment_skipped")
                        else:
                            llm_calls += 1
                            spent = llm_calls

                        assessment = normalize_hypothesis_assessment(analysis, assessment)
                        # Demote SUPPORTS+missing_conditions before recovery so
                        # typed gaps are non-covering for lookup_gaps / skip.
                        assessment = fail_closed_gap_support(assessment)

                        # Bounded recovery: at most one pass, ≤2 queries, no HYDE.
                        # Also recover once when:
                        # - pack nonempty but zero parts effectively cover, or
                        # - any documented_lookup lacks effective covering support
                        #   (incl. single-part; sibling crowding or SUPPORTS+gap).
                        pack_nonempty = bool(retrieval.packed.items)
                        lookup_gaps = list(
                            documented_lookup_gaps(analysis, assessment)
                        )
                        zero_covering = bool(assessment.parts) and not any(
                            effectively_covering(part) for part in assessment.parts
                        )
                        force_recovery = force_pack_recovery(
                            analysis, assessment, pack_nonempty=pack_nonempty
                        )
                        recovery_ran = False
                        # KB recovery re-runs hybrid retrieve. When every
                        # documented_lookup is already effectively covering, VP-only
                        # need_recovery must not burn the pass - conversation
                        # parts bind via H-labels, and a VP-focused re-retrieve
                        # can displace covering documented_lookup evidence.
                        skip_conv_recovery = skip_conversation_only_recovery(
                            analysis, assessment, pack_nonempty=pack_nonempty
                        )
                        if skip_conv_recovery:
                            notes.append("recovery_skipped_conversation_only")
                        if (
                            (assessment.need_recovery or force_recovery)
                            and not skip_conv_recovery
                            and remaining_calls(budget, spent=spent) >= 1
                        ):
                            if force_recovery and not assessment.need_recovery:
                                notes.append(
                                    "recovery_forced_zero_covering"
                                    if zero_covering
                                    else "recovery_forced_lookup_gap"
                                )
                            need_recovery_ids = [
                                part.part_id for part in assessment.parts if part.need_recovery
                            ]
                            recovery_targets = build_recovery_query_targets(
                                analysis.parts,
                                lookup_gaps=lookup_gaps,
                                need_recovery_part_ids=need_recovery_ids,
                                recovery_queries=assessment.recovery_queries,
                                max_queries=2,
                            )
                            expanded_gaps = lookup_gaps_for_empty_force_targets(
                                analysis.parts,
                                lookup_gaps,
                                force_recovery=force_recovery,
                                has_recovery_targets=bool(recovery_targets),
                            )
                            if expanded_gaps is not None:
                                # Force path with empty need_recovery: still target gaps.
                                recovery_targets = build_recovery_query_targets(
                                    analysis.parts,
                                    lookup_gaps=expanded_gaps,
                                    need_recovery_part_ids=need_recovery_ids,
                                    recovery_queries=assessment.recovery_queries,
                                    max_queries=2,
                                )
                            if recovery_targets:
                                recovery_ran = True
                                with recorder.span(StageName.RECOVERY_TOTAL):
                                    try:
                                        with recorder.span(
                                            StageName.RETRIEVAL,
                                            occurrence=recovery_retrieval_occ,
                                        ):
                                            retrieval = await retrieval_service.retrieve_parts(
                                                question,
                                                analysis.parts,
                                                corpus_name=corpus_name,
                                                mode=mode,
                                                expand=expand,
                                                extra_sparse_queries=recovery_targets,
                                                prior_hits=retrieval.fused_hits,
                                                extras_only=True,
                                            )
                                        embedding_calls += retrieval.provider_embedding_calls
                                        notes.append("recovery_pass")
                                        with recorder.span(
                                            StageName.ASSESSMENT,
                                            occurrence=1,
                                        ) as recovery_assess_span:
                                            re_assess, assessment_pack = await assessor.assess(
                                                analysis,
                                                retrieval.packed,
                                                force=True,
                                            )
                                            llm_calls += 1
                                            recovery_assess_span.set_llm_delta(1)
                                        if re_assess is not None:
                                            assessment = normalize_hypothesis_assessment(
                                                analysis,
                                                re_assess,
                                            )
                                    except (StructuredFailure, IndexValidationError):
                                        notes.append("recovery_failed")
                                        if not recorder.has_stage(
                                            StageName.RETRIEVAL,
                                            occurrence=recovery_retrieval_occ,
                                        ):
                                            recorder.record_skipped(
                                                StageName.RETRIEVAL,
                                                reason_code=LatencyReasonCode.NOT_APPLICABLE,
                                                occurrence=recovery_retrieval_occ,
                                            )
                                        if not recorder.has_stage(
                                            StageName.ASSESSMENT, occurrence=1
                                        ):
                                            recorder.record_skipped(
                                                StageName.ASSESSMENT,
                                                reason_code=LatencyReasonCode.NOT_APPLICABLE,
                                                occurrence=1,
                                            )
                        if not recovery_ran:
                            recorder.record_skipped(
                                StageName.RECOVERY_TOTAL,
                                reason_code=LatencyReasonCode.NOT_APPLICABLE,
                            )
                            if not recorder.has_stage(
                                StageName.RETRIEVAL,
                                occurrence=recovery_retrieval_occ,
                            ):
                                recorder.record_skipped(
                                    StageName.RETRIEVAL,
                                    reason_code=LatencyReasonCode.NOT_APPLICABLE,
                                    occurrence=recovery_retrieval_occ,
                                )
                            if not recorder.has_stage(StageName.ASSESSMENT, occurrence=1):
                                recorder.record_skipped(
                                    StageName.ASSESSMENT,
                                    reason_code=LatencyReasonCode.NOT_APPLICABLE,
                                    occurrence=1,
                                )

                        # Apply support annotations onto labels (shared helper).
                        label_probe = assign_labels(assessment_pack)
                        selected = {
                            evidence_id
                            for assessed_part in assessment.parts
                            for evidence_id in assessed_part.selected_evidence_ids
                        }
                        assessment = fail_closed_gap_support(assessment)
                        labels = project_assessment_support(label_probe, assessment)
                        # Prefer selected evidence ordering when assessment chose a subset.
                        if selected:
                            preferred = [
                                label
                                for label in labels
                                if label.label in selected or str(label.chunk_id) in selected
                            ]
                            if preferred:
                                labels = tuple(preferred) + tuple(
                                    label for label in labels if label not in preferred
                                )

                        answering = AnsweringService(
                            llm,
                            model=settings.active_openai_model,
                            max_output_tokens=settings.answer_max_output_tokens,
                            on_metadata=_sink_for(LlmCallStage.answer, llm_call_metadata),
                        )
                        label_map = {label.label: label for label in labels}
                        publication = build_b1_publication_plan(
                            analysis,
                            assessment,
                            user_history_available=bool(user_history_allowlist(history_labels)),
                        )
                        b1_filter = publication.b1_active
                        b1_active_flag = publication.b1_active
                        allowed_part_ids = publication.allowed_part_ids if b1_filter else None
                        knowledge_part_ids = (
                            publication.normal_publishable_part_ids
                            | publication.conflict_publishable_part_ids
                        )
                        b1_allowed_part_ids = tuple(sorted(publication.allowed_part_ids))

                        # B1 early exit: no generation allowlist (S, conflict, or
                        # typed conversation candidacy).
                        if b1_filter and not publication.allowed_part_ids:
                            unanswered = tuple(part.part_id for part in analysis.parts)
                            structured = StructuredAnswer(
                                proposed_status=AnswerStatus.ABSTAINED,
                                claims=(),
                                unanswered_part_ids=unanswered,
                                clarification_question=None,
                                conflicting_evidence_ids=(),
                                answer_structure="claims",
                            )
                            notes.append("b1_early_abstain_no_publishable")
                            terminal_branch = "b1_early_abstain_no_publishable"
                            answer_stage_ran = False
                            post_b1_claim_ids = ()
                            with recorder.span(StageName.COVERAGE_STATUS):
                                published = _publish(
                                    structured,
                                    grounded=False,
                                    labels=labels,
                                    analysis=analysis,
                                    llm_calls=llm_calls,
                                    embedding_calls=embedding_calls,
                                    assessment_skipped=assessment_skipped,
                                    repaired=False,
                                    notes=tuple(notes),
                                )
                            for stage in (
                                StageName.ANSWER,
                                StageName.STRUCTURED_VALIDATION,
                                StageName.VERIFICATION,
                                StageName.REPAIR,
                            ):
                                recorder.record_skipped(
                                    stage,
                                    reason_code=LatencyReasonCode.EARLY_EXIT,
                                    occurrence=0,
                                )
                            outcome = AskResult(
                                answer=published,
                                analysis=analysis,
                                retrieval=retrieval,
                                assessment=assessment,
                            )
                        else:
                            ensure_deadline()
                            with recorder.span(StageName.ANSWER) as answer_span:
                                try:
                                    structured = await answering.generate(
                                        analysis,
                                        labels=labels,
                                        assessment=assessment,
                                        allowed_part_ids=allowed_part_ids,
                                        history_labels=history_labels,
                                    )
                                    draft_structured = structured
                                    answer_stage_ran = True
                                    llm_calls += answering.answer_attempts or 1
                                    answer_span.set_llm_delta(answering.answer_attempts or 1)
                                    if answering.answer_budget_recovery:
                                        notes.append(
                                            "answer_budget_recovery:max_output_tokens"
                                        )
                                    if answering.answer_schema_recovery:
                                        notes.append("answer_schema_recovery")
                                except (StructuredFailure, IndexValidationError) as exc:
                                    failure = _coerce_structured_failure(
                                        exc, stage=FailureStage.ANSWER
                                    )
                                    answer_span.fail(failure.info.reason)
                                    unanswered = tuple(part.part_id for part in analysis.parts)
                                    published = _soft_error_answer(
                                        failure=failure,
                                        causing_exc=exc,
                                        legacy_note="answer_error",
                                        llm_calls=llm_calls,
                                        embedding_calls=embedding_calls,
                                        unanswered_parts=unanswered,
                                        total_parts=len(analysis.parts),
                                        assessment_skipped=assessment_skipped,
                                        prior_notes=tuple(notes),
                                    )
                                    outcome = AskResult(
                                        answer=published,
                                        analysis=analysis,
                                        retrieval=retrieval,
                                        assessment=assessment,
                                    )
                            if outcome is not None:
                                recorder.skip_pipeline_leaves(
                                    reason_code=LatencyReasonCode.EARLY_EXIT
                                )
                            else:
                                assert retrieval is not None
                                generation_id = retrieval.generation_id

                                def _apply_b1_strip(
                                    answer: StructuredAnswer,
                                ) -> StructuredAnswer:
                                    if not b1_filter or allowed_part_ids is None:
                                        return answer
                                    stripped = strip_claims_outside_allowlist(
                                        answer.claims,
                                        allowed_part_ids,
                                        knowledge_part_ids=knowledge_part_ids,
                                    )
                                    if stripped == answer.claims:
                                        return answer
                                    return answer.model_copy(update={"claims": stripped})

                                structured = _apply_b1_strip(structured)
                                structured, assessment = (
                                    align_documented_absence_publication(
                                        structured, assessment
                                    )
                                )
                                structured = coerce_claims_for_absence_attested(
                                    structured, assessment
                                )
                                post_b1_claim_ids = tuple(
                                    claim.claim_id for claim in structured.claims
                                )
                                with recorder.span(
                                    StageName.STRUCTURED_VALIDATION, occurrence=0
                                ) as draft_validation_span:
                                    validation = validate_structured_answer(
                                        structured,
                                        analysis=analysis,
                                        assessment=assessment,
                                        labels=labels,
                                        generation_id=generation_id,
                                        history_labels=history_labels,
                                    )
                                    if not validation.ok:
                                        draft_validation_span.fail(
                                            LatencyReasonCode.VALIDATION_FAILED
                                        )

                                verifier = VerificationService(
                                    llm,
                                    model=settings.active_openai_model,
                                    verifier_max_output_tokens=(
                                        settings.verifier_max_output_tokens
                                    ),
                                    repair_max_output_tokens=(settings.repair_max_output_tokens),
                                    on_metadata_verify=_sink_for(
                                        LlmCallStage.verification, llm_call_metadata
                                    ),
                                    on_metadata_repair=_sink_for(
                                        LlmCallStage.repair, llm_call_metadata
                                    ),
                                )
                                repaired = False
                                draft_validation_codes = tuple(
                                    dict.fromkeys(issue.code for issue in validation.issues)
                                )
                                verify_issue_codes = ()
                                repair_issue_codes = list(draft_validation_codes)

                                ensure_deadline()
                                with recorder.span(StageName.VERIFICATION) as verify_span:
                                    try:
                                        verified = await verifier.verify(
                                            analysis,
                                            structured,
                                            labels,
                                            history_labels=history_labels,
                                        )
                                    except (
                                        StructuredFailure,
                                        IndexValidationError,
                                    ) as exc:
                                        failure = _coerce_structured_failure(
                                            exc,
                                            stage=FailureStage.VERIFIER,
                                        )
                                        verify_span.fail(failure.info.reason)
                                        v_attempts = _append_verifier_budget_notes(
                                            notes, verifier
                                        )
                                        llm_calls += v_attempts
                                        verify_span.set_llm_delta(v_attempts)
                                        unanswered = tuple(
                                            part.part_id for part in analysis.parts
                                        )
                                        published = _soft_error_answer(
                                            failure=failure,
                                            causing_exc=exc,
                                            legacy_note="verifier_error",
                                            llm_calls=llm_calls,
                                            embedding_calls=embedding_calls,
                                            unanswered_parts=unanswered,
                                            total_parts=len(analysis.parts),
                                            assessment_skipped=assessment_skipped,
                                            prior_notes=tuple(notes),
                                        )
                                        outcome = AskResult(
                                            answer=published,
                                            analysis=analysis,
                                            retrieval=retrieval,
                                            assessment=assessment,
                                        )
                                        verified = None
                                    else:
                                        if verified is not None:
                                            v_attempts = _append_verifier_budget_notes(
                                                notes, verifier
                                            )
                                            llm_calls += v_attempts
                                            verify_span.set_llm_delta(v_attempts)
                                            if verified.issues:
                                                verify_issue_codes = tuple(
                                                    dict.fromkeys(
                                                        issue.code for issue in verified.issues
                                                    )
                                                )
                                                repair_issue_codes.extend(verify_issue_codes)
                                                validation = _merge_verify_issues(
                                                    validation, verify_issue_codes
                                                )
                                if outcome is not None:
                                    recorder.skip_pipeline_leaves(
                                        reason_code=LatencyReasonCode.EARLY_EXIT
                                    )

                                if outcome is None:
                                    draft_claim_count = len(structured.claims)
                                    if not validation.ok and repair_allowed(
                                        budget,
                                        spent=llm_calls,
                                        has_draft_claims=draft_claim_count > 0,
                                    ):
                                        if remaining_calls(budget, spent=llm_calls) < 1:
                                            notes.append("repair_budget_floor")
                                        _append_repair_trigger_notes(
                                            notes,
                                            validation_codes=draft_validation_codes,
                                            verify_codes=verify_issue_codes,
                                        )
                                        ensure_deadline()
                                        with recorder.span(StageName.REPAIR) as repair_span:
                                            try:
                                                structured = await verifier.repair(
                                                    analysis,
                                                    structured,
                                                    labels=labels,
                                                    issues=tuple(
                                                        ValidationIssue(code=code)
                                                        for code in repair_issue_codes
                                                    )
                                                    or validation.issues,
                                                    allowed_refs=label_allowlist(labels),
                                                    history_labels=history_labels,
                                                )
                                                llm_calls += 1
                                                repair_span.set_llm_delta(1)
                                                repaired = True
                                                structured = _apply_b1_strip(structured)
                                            except (
                                                StructuredFailure,
                                                IndexValidationError,
                                            ) as exc:
                                                failure = _coerce_structured_failure(
                                                    exc, stage=FailureStage.REPAIR
                                                )
                                                repair_span.fail(failure.info.reason)
                                                notes.append(f"failure:{failure.info.reason.value}")
                                                notes.append("repair_failed")
                                                structured = _safe_status(
                                                    analysis,
                                                    assessment,
                                                    labels=label_map,
                                                )
                                        with recorder.span(
                                            StageName.STRUCTURED_VALIDATION,
                                            occurrence=1,
                                        ) as repair_validation_span:
                                            validation = validate_structured_answer(
                                                structured,
                                                analysis=analysis,
                                                assessment=assessment,
                                                labels=labels,
                                                generation_id=generation_id,
                                                history_labels=history_labels,
                                            )
                                            if not validation.ok:
                                                repair_validation_span.fail(
                                                    LatencyReasonCode.VALIDATION_FAILED
                                                )
                                        if repaired and validation.ok:
                                            (
                                                validation,
                                                post_codes,
                                                post_delta,
                                            ) = await _post_repair_verify_gate(
                                                verifier=verifier,
                                                analysis=analysis,
                                                structured=structured,
                                                labels=labels,
                                                history_labels=history_labels,
                                                recorder=recorder,
                                                notes=notes,
                                                validation=validation,
                                            )
                                            llm_calls += post_delta
                                            if post_codes:
                                                verify_issue_codes = tuple(
                                                    dict.fromkeys(
                                                        [*verify_issue_codes, *post_codes]
                                                    )
                                                )
                                        elif repaired and not validation.ok:
                                            notes.append("repair_failed")
                                            if verify_issue_codes:
                                                validation = _merge_verify_issues(
                                                    validation, verify_issue_codes
                                                )
                                    elif not validation.ok:
                                        notes.append("repair_skipped_no_budget")
                                        recorder.record_skipped(
                                            StageName.REPAIR,
                                            reason_code=LatencyReasonCode.NOT_APPLICABLE,
                                        )
                                    else:
                                        recorder.record_skipped(
                                            StageName.REPAIR,
                                            reason_code=LatencyReasonCode.NOT_APPLICABLE,
                                        )

                                    with recorder.span(StageName.COVERAGE_STATUS):
                                        if not validation.ok:
                                            notes.extend(
                                                f"validation:{issue.code}"
                                                for issue in validation.issues
                                            )
                                            if _validation_has_semantic_verifier_issues(
                                                validation
                                            ):
                                                salvaged = None
                                            else:
                                                salvaged = _salvage_valid_claims(
                                                    structured,
                                                    analysis=analysis,
                                                    assessment=assessment,
                                                    labels=labels,
                                                    generation_id=generation_id,
                                                    history_labels=history_labels,
                                                )
                                            if salvaged is not None:
                                                salvaged = _apply_b1_strip(salvaged)
                                                if salvaged.claims:
                                                    salvaged = apply_hypothesis_coverage(
                                                        analysis,
                                                        salvaged,
                                                        assessment,
                                                        labels,
                                                    )
                                                    recheck = validate_structured_answer(
                                                        salvaged,
                                                        analysis=analysis,
                                                        assessment=assessment,
                                                        labels=labels,
                                                        generation_id=generation_id,
                                                        history_labels=history_labels,
                                                    )
                                                    if recheck.ok and salvaged.claims:
                                                        structured = salvaged
                                                        notes.append("validation_salvaged_partial")
                                                        terminal_branch = (
                                                            "validation_salvaged_partial"
                                                        )
                                                    else:
                                                        salvaged = None
                                                else:
                                                    salvaged = None
                                            if salvaged is None:
                                                structured = _safe_status(
                                                    analysis,
                                                    assessment,
                                                    labels=label_map,
                                                )
                                                grounded = False
                                                notes.append("validation_failed_safe_status")
                                                terminal_branch = "validation_failed_safe_status"
                                                post_b1_claim_ids = ()
                                            else:
                                                # Salvage can drop a publishable supports claim;
                                                # still run the same completeness pass as the
                                                # clean validation path so uncovered lookups
                                                # get one targeted repair opportunity.
                                                post_b1_claim_ids = tuple(
                                                    claim.claim_id for claim in structured.claims
                                                )
                                                repair = _coverage_with_optional_completeness_repair
                                                completeness = await repair(
                                                    structured=structured,
                                                    analysis=analysis,
                                                    assessment=assessment,
                                                    labels=labels,
                                                    generation_id=generation_id,
                                                    history_labels=history_labels,
                                                    publication=publication,
                                                    verifier=verifier,
                                                    budget=budget,
                                                    llm_calls=llm_calls,
                                                    already_repaired=repaired,
                                                    strip_claims=_apply_b1_strip,
                                                )
                                                structured = completeness.structured
                                                llm_calls += completeness.llm_calls_delta
                                                repaired = completeness.repaired
                                                notes.extend(completeness.notes)
                                                missing_publishable_part_ids = (
                                                    completeness.missing_publishable_part_ids
                                                )
                                                if completeness.terminal_branch is not None:
                                                    terminal_branch = completeness.terminal_branch
                                                post_b1_claim_ids = tuple(
                                                    claim.claim_id for claim in structured.claims
                                                )
                                                grounded = grounded_allowed(
                                                    structured.proposed_status,
                                                    has_claims=bool(structured.claims),
                                                    claims=structured.claims,
                                                )
                                        else:
                                            structured = _apply_b1_strip(structured)
                                            post_b1_claim_ids = tuple(
                                                claim.claim_id for claim in structured.claims
                                            )
                                            completeness = (
                                                await _coverage_with_optional_completeness_repair(
                                                    structured=structured,
                                                    analysis=analysis,
                                                    assessment=assessment,
                                                    labels=labels,
                                                    generation_id=generation_id,
                                                    history_labels=history_labels,
                                                    publication=publication,
                                                    verifier=verifier,
                                                    budget=budget,
                                                    llm_calls=llm_calls,
                                                    already_repaired=repaired,
                                                    strip_claims=_apply_b1_strip,
                                                )
                                            )
                                            structured = completeness.structured
                                            llm_calls += completeness.llm_calls_delta
                                            repaired = completeness.repaired
                                            notes.extend(completeness.notes)
                                            missing_publishable_part_ids = (
                                                completeness.missing_publishable_part_ids
                                            )
                                            if completeness.terminal_branch is not None:
                                                terminal_branch = completeness.terminal_branch
                                            elif terminal_branch is None:
                                                terminal_branch = "published"
                                            grounded = grounded_allowed(
                                                structured.proposed_status,
                                                has_claims=bool(structured.claims),
                                                claims=structured.claims,
                                            )
                                            if repaired and not any(
                                                note.startswith("completeness_repair")
                                                for note in completeness.notes
                                            ):
                                                notes.append("repair_succeeded")

                                        published = _publish(
                                            structured,
                                            grounded=grounded,
                                            labels=labels,
                                            analysis=analysis,
                                            llm_calls=llm_calls,
                                            embedding_calls=embedding_calls,
                                            assessment_skipped=assessment_skipped,
                                            repaired=repaired,
                                            notes=tuple(notes),
                                        )
                                    outcome = AskResult(
                                        answer=published,
                                        analysis=analysis,
                                        retrieval=retrieval,
                                        assessment=assessment,
                                    )
    finally:
        if not recorder.has_stage(StageName.TOTAL_PIPELINE):
            try:
                duration_ms = max(0, (recorder.now_ns() - pipeline_start_ns) // 1_000_000)
                recorder.record_success(StageName.TOTAL_PIPELINE, duration_ms=duration_ms)
            except Exception:
                pass
        if outcome is not None:
            meta_tuple = tuple(llm_call_metadata)
            if terminal_branch is None:
                for note in outcome.answer.trace_notes:
                    if note.startswith("failure:") or note.endswith("_error"):
                        terminal_branch = note
                        break
                if terminal_branch is None:
                    terminal_branch = outcome.answer.status.value
            quality = QualityTrace(
                analysis_dump=_analysis_dump(outcome.analysis),
                retrieval_hits=_retrieval_hit_ids(outcome.retrieval),
                assessment_summary=_assessment_summary(outcome.assessment),
                draft_claims=_draft_claim_traces(draft_structured),
                draft_validation_codes=draft_validation_codes,
                verify_issue_codes=verify_issue_codes,
                final_status=outcome.answer.status.value,
                final_coverage=_coverage_dump(outcome.answer),
                repaired=bool(outcome.answer.repaired),
                terminal_branch=terminal_branch,
                b1_active=b1_active_flag,
                b1_allowed_part_ids=b1_allowed_part_ids,
                answer_stage_ran=answer_stage_ran,
                post_b1_claim_ids=post_b1_claim_ids,
                missing_publishable_part_ids=missing_publishable_part_ids,
            )
            # Optional local-only sidecar when debug_trace_dir is set (never AskResponse).
            trace_dir = resolve_debug_trace_dir()
            if trace_dir and request_id:
                try:
                    out = Path(trace_dir)
                    if "tmp" in {part.lower() for part in out.resolve().parts}:
                        out.mkdir(parents=True, exist_ok=True)
                        payload = {
                            "request_id": request_id,
                            "terminal_branch": quality.terminal_branch,
                            "final_status": quality.final_status,
                            "missing_publishable_part_ids": list(
                                quality.missing_publishable_part_ids
                            ),
                            "b1_active": quality.b1_active,
                            "b1_allowed_part_ids": list(quality.b1_allowed_part_ids),
                            "assessment_summary": quality.assessment_summary,
                            "draft_validation_codes": list(quality.draft_validation_codes),
                            "recovery_queries": list(
                                getattr(outcome.retrieval, "recovery_queries", ()) or ()
                            ),
                            "notes": list(outcome.answer.trace_notes),
                            "analysis_parts": (
                                [
                                    {
                                        "part_id": part.get("part_id"),
                                        "answer_mode": part.get("answer_mode"),
                                        "text": part.get("text"),
                                    }
                                    for part in (quality.analysis_dump or {}).get("parts") or []
                                ]
                                if isinstance(quality.analysis_dump, dict)
                                else []
                            ),
                        }
                        (out / f"{request_id}.json").write_text(
                            json.dumps(payload, indent=2),
                            encoding="utf-8",
                        )
                except Exception:
                    pass
            if owns_recorder:
                outcome = _attach_latency(
                    outcome,
                    recorder,
                    llm_call_metadata=meta_tuple,
                    quality_trace=quality,
                )
            elif outcome.llm_call_metadata != meta_tuple or outcome.quality_trace is not quality:
                outcome = AskResult(
                    answer=outcome.answer,
                    analysis=outcome.analysis,
                    retrieval=outcome.retrieval,
                    assessment=outcome.assessment,
                    latency=outcome.latency,
                    llm_call_metadata=meta_tuple,
                    quality_trace=quality,
                )
        else:
            # Cancel/timeout with no publishable outcome: still freeze stage evidence.
            try:
                trace = recorder.freeze()
                side = get_ask_side_channel()
                if side is not None:
                    side.last_latency_trace = trace
                    if side.latency_recorder is None:
                        side.latency_recorder = recorder
                if request_id:
                    persist_latency_snapshot(
                        request_id=request_id,
                        trace=trace,
                        reason="pipeline_cancelled_or_failed",
                    )
            except Exception:
                pass
        await llm.close()
        _ask_request_id.reset(request_token)
    assert outcome is not None
    return outcome
