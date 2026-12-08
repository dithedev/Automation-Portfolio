"""Define immutable records exchanged by embedding and index adapters."""

import math
from datetime import datetime
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.texts.indexing import (
    INDEX_DENSE_VECTOR_INVALID,
    INDEX_POINT_ID_MISMATCH,
    INDEX_SPARSE_TEXT_EMPTY,
)


class IndexRecord(BaseModel):
    """Reject unknown adapter fields and prevent result mutation."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class ProviderEmbedding(IndexRecord):
    """Retain one provider vector together with its response position."""

    index: int = Field(ge=0)
    vector: tuple[float, ...] = Field(min_length=1)


class ProviderEmbeddingBatch(IndexRecord):
    """Return one provider response and its billed input-token count."""

    items: tuple[ProviderEmbedding, ...]
    prompt_tokens: int = Field(ge=0)


class DenseEmbedding(IndexRecord):
    """Bind one validated dense vector to the exact indexed input hash."""

    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    vector: tuple[float, ...] = Field(min_length=1)


class IndexPayload(IndexRecord):
    """Retain filterable chunk identity without duplicating canonical source text."""

    generation_id: UUID
    document_id: str = Field(min_length=1)
    document_version: str = Field(min_length=1)
    section_id: UUID
    section_anchor: str = Field(min_length=1)
    heading_path: tuple[str, ...] = Field(min_length=1)
    chunk_id: UUID
    parent_chunk_id: UUID
    previous_chunk_id: UUID | None = None
    next_chunk_id: UUID | None = None
    language: str = Field(min_length=1)
    authority: str = Field(min_length=1)
    effective_from: datetime
    effective_to: datetime | None
    topics: tuple[str, ...] = Field(min_length=1)
    structure_type: str = Field(min_length=1)
    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    start_offset: int = Field(ge=0)
    end_offset: int = Field(gt=0)
    is_exception: bool = False


class IndexPoint(IndexRecord):
    """Combine one child payload with validated dense and BM25 source inputs."""

    id: UUID
    dense_vector: tuple[float, ...] = Field(min_length=1)
    sparse_text: str = Field(min_length=1)
    payload: IndexPayload

    @field_validator("sparse_text")
    @classmethod
    def sparse_text_nonblank(cls, value: str) -> str:
        """Reject documents that cannot produce a meaningful sparse vector."""
        if not value.strip():
            raise ValueError(INDEX_SPARSE_TEXT_EMPTY)
        return value

    @field_validator("dense_vector")
    @classmethod
    def dense_vector_safe(cls, value: tuple[float, ...]) -> tuple[float, ...]:
        """Reject unsafe vectors again at the storage-boundary DTO."""
        if not all(math.isfinite(item) for item in value) or not any(item != 0.0 for item in value):
            raise ValueError(INDEX_DENSE_VECTOR_INVALID)
        return value

    @model_validator(mode="after")
    def matching_identity(self) -> Self:
        """Require the Qdrant point ID to equal its canonical chunk identity."""
        if self.id != self.payload.chunk_id:
            raise ValueError(INDEX_POINT_ID_MISMATCH)
        return self


class IndexVerification(IndexRecord):
    """Report exact generation collection checks performed before publication."""

    collection_name: str
    dimensions: int = Field(gt=0)
    points_count: int = Field(ge=0)
    generation_id: UUID
