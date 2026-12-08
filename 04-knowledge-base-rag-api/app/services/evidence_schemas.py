"""Structured contracts for evidence assessment and backend source labels."""

from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class EvidenceSupport(StrEnum):
    """Describe how packed candidates relate to one analysis part."""

    SUPPORTS = "supports"
    RELATED_ONLY = "related_only"
    IRRELEVANT = "irrelevant"
    CONFLICTING = "conflicting"
    ABSENCE_ATTESTED = "absence_attested"


class EvidenceRecord(BaseModel):
    """Reject unknown assessment fields and prevent mutation."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class PartAssessment(EvidenceRecord):
    """Retain assessment outcome for one knowledge part."""

    part_id: str = Field(min_length=1)
    support: EvidenceSupport
    selected_evidence_ids: tuple[str, ...] = ()
    missing_conditions: tuple[str, ...] = ()
    conflict_groups: tuple[tuple[str, ...], ...] = ()
    need_recovery: bool = False


class EvidenceAssessment(EvidenceRecord):
    """Expose the structured assessment returned before answer generation."""

    parts: tuple[PartAssessment, ...] = Field(min_length=1)
    need_recovery: bool = False
    recovery_queries: tuple[str, ...] = ()

    @field_validator("recovery_queries")
    @classmethod
    def _strip_queries(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Keep at most two non-empty recovery formulations."""
        cleaned = tuple(item.strip() for item in value if item.strip())
        return cleaned[:2]


class EvidenceLabel(EvidenceRecord):
    """Bind a stable S-label to packed evidence for citations."""

    label: str = Field(pattern=r"^S\d+$")
    chunk_id: UUID
    generation_id: UUID
    document_id: str = Field(min_length=1)
    document_version: str = Field(min_length=1)
    section_anchor: str = Field(min_length=1)
    start_offset: int = Field(ge=0)
    end_offset: int = Field(gt=0)
    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    excerpt: str = Field(min_length=1)
    url: str = Field(min_length=1)
    support: EvidenceSupport = EvidenceSupport.SUPPORTS
