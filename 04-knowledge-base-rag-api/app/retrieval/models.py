"""Define immutable retrieval candidates, packed evidence, and traces."""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class RetrievalRecord(BaseModel):
    """Reject unknown retrieval fields and prevent result mutation."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class SearchMode(StrEnum):
    """Select dense, sparse, or fused hybrid retrieval."""

    DENSE = "dense"
    SPARSE = "sparse"
    HYBRID = "hybrid"


class ScoreType(StrEnum):
    """Label ranking scores without implying model confidence."""

    DENSE = "dense"
    SPARSE = "sparse"
    RRF = "rrf"


class RankedHit(RetrievalRecord):
    """Retain one search hit with filterable payload identity and ranking score."""

    chunk_id: UUID
    score: float
    score_type: ScoreType
    generation_id: UUID
    document_id: str = Field(min_length=1)
    document_version: str = Field(min_length=1)
    section_id: UUID
    section_anchor: str = Field(min_length=1)
    heading_path: tuple[str, ...] = ()
    parent_chunk_id: UUID | None = None
    previous_chunk_id: UUID | None = None
    next_chunk_id: UUID | None = None
    authority: str = Field(min_length=1)
    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    start_offset: int = Field(ge=0)
    end_offset: int = Field(gt=0)
    is_exception: bool = False
    effective_from: datetime | None = None
    effective_to: datetime | None = None
    part_id: str | None = None
    part_ids: tuple[str, ...] = ()
    query_branch_ids: tuple[str, ...] = ()


class HydratedChunk(RetrievalRecord):
    """Bind a ranked hit to its canonical PostgreSQL source text."""

    hit: RankedHit
    text: str = Field(min_length=1)
    token_count: int = Field(gt=0)
    kind: str = Field(min_length=1)
    document_row_id: UUID
    role: str = "candidate"


class PackedEvidence(RetrievalRecord):
    """Expose the budget-limited evidence set returned to later stages."""

    generation_id: UUID
    collection_name: str
    mode: SearchMode
    items: tuple[HydratedChunk, ...]
    token_count: int = Field(ge=0)
    discarded: tuple[str, ...] = ()


class PartRetrievalTrace(RetrievalRecord):
    """Retain per-part rankings used for attribution and recovery diagnostics."""

    part_id: str
    dense_query: str
    sparse_query: str
    hits: tuple[RankedHit, ...] = ()


class RetrievalTrace(RetrievalRecord):
    """Capture inspectable rankings and packing decisions for CLI and eval."""

    question: str
    dense_query: str | None
    sparse_query: str | None
    mode: SearchMode
    generation_id: UUID
    collection_name: str
    dense_hits: tuple[RankedHit, ...] = ()
    sparse_hits: tuple[RankedHit, ...] = ()
    fused_hits: tuple[RankedHit, ...] = ()
    part_traces: tuple[PartRetrievalTrace, ...] = ()
    packed: PackedEvidence
    provider_embedding_calls: int = 0
    recovery_queries: tuple[str, ...] = ()
