"""Validate citation identity, spans, hashes, and exact quote presence."""

from collections.abc import Mapping
from uuid import UUID

from app.services.answer_schemas import StructuredAnswer
from app.services.evidence_schemas import EvidenceLabel
from app.texts.answering import VALIDATION_CITATION_INVALID


def _is_history_ref(ref: str) -> bool:
    """Return whether a ref uses the typed history H-namespace."""
    return ref.startswith("H") and ref[1:].isdigit()


def check_citations(
    answer: StructuredAnswer,
    labels: Mapping[str, EvidenceLabel],
    *,
    generation_id: UUID,
) -> list[str]:
    """Require every cited S-label to match the active packed evidence identity.

    History H-refs are validated by claim evidence_kind / role checks, not here.
    """
    issues: list[str] = []
    for claim in answer.claims:
        if claim.evidence_kind == "conversation":
            continue
        for ref in claim.evidence_refs:
            if _is_history_ref(ref):
                continue
            label = labels.get(ref)
            if label is None:
                issues.append(VALIDATION_CITATION_INVALID)
                continue
            if label.generation_id != generation_id:
                issues.append(VALIDATION_CITATION_INVALID)
            if label.end_offset <= label.start_offset:
                issues.append(VALIDATION_CITATION_INVALID)
            if len(label.content_hash) != 64:
                issues.append(VALIDATION_CITATION_INVALID)
            if not label.excerpt.strip():
                issues.append(VALIDATION_CITATION_INVALID)
            # Exact quote presence: claim may paraphrase; optional quoted substrings
            # inside claim text must appear verbatim in the labeled excerpt.
            for fragment in _quoted_fragments(claim.text):
                if fragment and fragment not in label.excerpt:
                    issues.append(VALIDATION_CITATION_INVALID)
    return issues


def _quoted_fragments(text: str) -> tuple[str, ...]:
    """Extract double-quoted spans that must match canonical excerpts exactly."""
    fragments: list[str] = []
    start: int | None = None
    for index, char in enumerate(text):
        if char == '"':
            if start is None:
                start = index + 1
            else:
                fragments.append(text[start:index])
                start = None
    return tuple(fragments)
