"""Compose deterministic validation checks for a structured answer."""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from app.conversation.memory import HistoryLabel
from app.services.answer_schemas import StructuredAnswer
from app.services.evidence_schemas import EvidenceAssessment, EvidenceLabel
from app.understanding.schemas import QueryAnalysis
from app.validation.citations import check_citations
from app.validation.claims import check_claim_evidence_kinds, check_claims
from app.validation.numbers import check_numbers
from app.validation.statuses import check_status_invariants, grounded_allowed


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    """Retain one deterministic validation failure code."""

    code: str


@dataclass(frozen=True, slots=True)
class ValidationResult:
    """Expose validation outcomes used by repair and publish paths."""

    ok: bool
    issues: tuple[ValidationIssue, ...]
    grounded: bool


def validate_structured_answer(
    answer: StructuredAnswer,
    *,
    analysis: QueryAnalysis,
    assessment: EvidenceAssessment,
    labels: tuple[EvidenceLabel, ...],
    generation_id: UUID,
    history_labels: Sequence[HistoryLabel] = (),
) -> ValidationResult:
    """Run status, claim, citation, and number checks before publish."""
    by_label = {label.label: label for label in labels}
    by_history = {label.label: label for label in history_labels}
    codes: list[str] = []
    codes.extend(check_status_invariants(answer, analysis, assessment, by_label))
    codes.extend(
        check_claim_evidence_kinds(
            answer,
            s_labels=by_label,
            history_labels=by_history,
        )
    )
    codes.extend(
        check_claims(
            answer,
            analysis,
            by_label,
            assessment=assessment,
            history_labels=by_history,
        )
    )
    codes.extend(check_citations(answer, by_label, generation_id=generation_id))
    codes.extend(check_numbers(answer, by_label, history_labels=by_history))
    # Deduplicate while preserving order.
    unique = tuple(dict.fromkeys(codes))
    issues = tuple(ValidationIssue(code=code) for code in unique)
    ok = not issues
    grounded = ok and grounded_allowed(
        answer.proposed_status,
        has_claims=bool(answer.claims),
        claims=answer.claims,
    )
    return ValidationResult(ok=ok, issues=issues, grounded=grounded)
