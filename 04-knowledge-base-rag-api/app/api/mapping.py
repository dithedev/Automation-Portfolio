"""Map internal published answers onto the public AskResponse DTO."""

from __future__ import annotations

from uuid import UUID

from app.api.schemas import (
    ApiClaim,
    ApiSource,
    AskResponse,
    HistorySource,
    SessionInfo,
    SourceSpan,
)
from app.domain.enums import AnswerStatus
from app.services.answer_schemas import PublishedAnswer
from app.services.ask_pipeline import AskResult
from app.texts.api import (
    ANSWER_ABSTAINED,
    ANSWER_CONFLICT,
    ANSWER_INTERACTION,
    ANSWER_TECHNICAL_ERROR,
)
from app.understanding.schemas import QueryAnalysis

_REASON_BY_STATUS: dict[AnswerStatus, str | None] = {
    AnswerStatus.ANSWERED: None,
    AnswerStatus.PARTIAL: "INSUFFICIENT_EVIDENCE_FOR_ALL_PARTS",
    AnswerStatus.ABSTAINED: "NO_SUPPORTING_EVIDENCE",
    AnswerStatus.CLARIFICATION: "CLARIFICATION_REQUIRED",
    AnswerStatus.CONFLICT: "CONFLICTING_EVIDENCE",
    AnswerStatus.INTERACTION: "INTERACTION_ONLY",
    AnswerStatus.ERROR: "TECHNICAL_ERROR",
}


def language_support_level(answer_language: str) -> str:
    """Mark only English as evaluated for the current release."""
    return "evaluated" if answer_language.lower().startswith("en") else "best_effort"


def coverage_label(answer: PublishedAnswer) -> str:
    """Derive a coarse coverage string from the published status and parts."""
    if answer.status is AnswerStatus.ANSWERED:
        return "full"
    if answer.status is AnswerStatus.PARTIAL:
        return "partial"
    if answer.status is AnswerStatus.ABSTAINED:
        return "none"
    return answer.status.value


def compose_answer_text(answer: PublishedAnswer) -> str:
    """Join claim texts for the top-level answer field without inventing facts."""
    if answer.clarification_question and not answer.claims:
        return answer.clarification_question
    if not answer.claims:
        if answer.status is AnswerStatus.INTERACTION:
            return ANSWER_INTERACTION
        if answer.status is AnswerStatus.ABSTAINED:
            return ANSWER_ABSTAINED
        if answer.status is AnswerStatus.CONFLICT:
            return ANSWER_CONFLICT
        if answer.status is AnswerStatus.ERROR:
            return ANSWER_TECHNICAL_ERROR
        return ""
    return " ".join(claim.text for claim in answer.claims)


def map_ask_result(
    result: AskResult,
    *,
    request_id: str,
    history_sources: tuple[HistorySource, ...] = (),
    session: SessionInfo | None = None,
    answer_language_override: str | None = None,
) -> AskResponse:
    """Convert an AskResult into the public HTTP response."""
    published = result.answer
    analysis: QueryAnalysis | None = result.analysis
    detected = analysis.detected_language if analysis is not None else "en"
    answer_language = answer_language_override or (
        analysis.answer_language if analysis is not None else detected
    )
    if answer_language == "auto":
        answer_language = detected

    sources_by_id: dict[str, ApiSource] = {}
    for label in published.evidence_labels:
        sources_by_id[label.label] = ApiSource(
            source_id=label.label,
            document_id=label.document_id,
            title="",
            heading=label.section_anchor,
            document_version=label.document_version,
            source_spans=[SourceSpan(start_offset=label.start_offset, end_offset=label.end_offset)],
            excerpt=label.excerpt,
            url=label.url,
        )
    for claim in published.claims:
        for source in claim.sources:
            sources_by_id.setdefault(
                source.label,
                ApiSource(
                    source_id=source.label,
                    document_id=source.document_id,
                    title="",
                    heading=source.section_anchor,
                    document_version="",
                    source_spans=[
                        SourceSpan(
                            start_offset=source.start_offset,
                            end_offset=source.end_offset,
                        )
                    ],
                    excerpt=source.excerpt,
                    url=source.url,
                ),
            )

    claims = [
        ApiClaim(
            claim_id=claim.claim_id,
            text=claim.text,
            source_ids=[source.label for source in claim.sources] + list(claim.history_refs),
        )
        for claim in published.claims
    ]

    generation: str | None = None
    if result.retrieval is not None and result.retrieval.generation_id != UUID(int=0):
        generation = str(result.retrieval.generation_id)
    elif published.evidence_labels:
        generation = str(published.evidence_labels[0].generation_id)

    interpreted = analysis.resolved_question if analysis is not None else None
    return AskResponse(
        request_id=request_id,
        status=published.status.value,
        answer=compose_answer_text(published),
        grounded=published.grounded,
        coverage=coverage_label(published),
        claims=claims,
        sources=list(sources_by_id.values()),
        history_sources=list(history_sources),
        unanswered_parts=list(published.unanswered_parts),
        clarification_question=published.clarification_question,
        reason_code=_REASON_BY_STATUS.get(published.status),
        interpreted_question=interpreted,
        detected_language=detected,
        answer_language=answer_language,
        language_support_level=(
            "evaluated" if language_support_level(answer_language) == "evaluated" else "best_effort"
        ),
        index_generation=generation,
        model_profile="balanced",
        session=session,
    )
