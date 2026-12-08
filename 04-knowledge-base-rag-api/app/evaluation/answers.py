"""Score citation validity for published answers."""

from __future__ import annotations

from app.domain.enums import AnswerStatus
from app.services.answer_schemas import PublishedAnswer


def citations_valid(answer: PublishedAnswer) -> bool:
    """Require every published claim source to carry identity and span fields."""
    if answer.status is AnswerStatus.ERROR:
        return True
    if not answer.claims:
        return True
    for claim in answer.claims:
        if not claim.sources:
            return False
        for source in claim.sources:
            if not source.label.startswith("S"):
                return False
            if source.end_offset <= source.start_offset:
                return False
            if len(source.content_hash) != 64:
                return False
            if not source.excerpt.strip():
                return False
            label_meta = next(
                (item for item in answer.evidence_labels if item.label == source.label),
                None,
            )
            if label_meta is None:
                return False
            if source.excerpt != label_meta.excerpt:
                return False
    return True
