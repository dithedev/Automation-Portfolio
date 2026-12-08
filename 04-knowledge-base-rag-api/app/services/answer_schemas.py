"""Structured contracts for answer generation, verification, and published DTOs."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import AnswerStatus
from app.observability.latency import LatencyTrace
from app.services.evidence_schemas import EvidenceLabel
from app.understanding.schemas import RiskTag

ClaimType = Literal[
    "fact",
    "rule",
    "exception",
    "numeric",
    "comparison",
    "procedure",
    "absence",
    "other",
]

ClaimEvidenceKind = Literal["knowledge", "conversation"]


class AnswerRecord(BaseModel):
    """Reject unknown answer fields and prevent mutation."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class AnswerClaim(AnswerRecord):
    """Retain one atomic claim with backend evidence labels."""

    claim_id: str = Field(min_length=1)
    part_id: str = Field(min_length=1)
    text: str = Field(min_length=1)
    evidence_refs: tuple[str, ...] = ()
    claim_type: ClaimType = "fact"
    evidence_kind: ClaimEvidenceKind = "knowledge"
    risk_tags: tuple[RiskTag, ...] = ()


class StructuredAnswer(AnswerRecord):
    """Expose the model-proposed answer before deterministic validation."""

    proposed_status: AnswerStatus
    claims: tuple[AnswerClaim, ...] = ()
    unanswered_part_ids: tuple[str, ...] = ()
    clarification_question: str | None = None
    conflicting_evidence_ids: tuple[str, ...] = ()
    answer_structure: str = "claims"


class VerifierIssue(AnswerRecord):
    """Retain one semantic verifier finding without replacing deterministic checks."""

    code: str = Field(min_length=1)
    claim_ids: tuple[str, ...] = ()
    message: str = Field(min_length=1)


class VerifierResult(AnswerRecord):
    """Expose verifier issues for an optional single repair pass."""

    issues: tuple[VerifierIssue, ...] = ()


class PublishedSource(AnswerRecord):
    """Attach backend citation metadata to a published claim."""

    label: str
    excerpt: str
    url: str
    document_id: str
    section_anchor: str
    start_offset: int
    end_offset: int
    generation_id: UUID
    content_hash: str


class PublishedClaim(AnswerRecord):
    """Expose one validated claim with backend-resolved sources."""

    claim_id: str
    part_id: str
    text: str
    claim_type: ClaimType
    evidence_kind: ClaimEvidenceKind = "knowledge"
    risk_tags: tuple[RiskTag, ...] = ()
    sources: tuple[PublishedSource, ...] = ()
    history_refs: tuple[str, ...] = ()


class CoverageSummary(AnswerRecord):
    """Summarize part coverage for CLI and evaluation."""

    answered_parts: int = Field(ge=0)
    total_parts: int = Field(ge=0)
    unanswered_part_ids: tuple[str, ...] = ()


class PublishedAnswer(AnswerRecord):
    """Final answer object consumed by CLI eval and future HTTP adapters."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    status: AnswerStatus
    grounded: bool
    claims: tuple[PublishedClaim, ...] = ()
    unanswered_parts: tuple[str, ...] = ()
    clarification_question: str | None = None
    coverage: CoverageSummary
    evidence_labels: tuple[EvidenceLabel, ...] = ()
    llm_calls: int = 0
    embedding_calls: int = 0
    assessment_skipped: bool = False
    repaired: bool = False
    trace_notes: tuple[str, ...] = ()
    failure_stage: str | None = None
    failure_reason_code: str | None = None
    failure_retryable: bool | None = None
    provider_attempts: int | None = None
    provider_retries: int | None = None
    latency: LatencyTrace | None = None
