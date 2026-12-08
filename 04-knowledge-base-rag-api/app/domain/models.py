"""Provide immutable typed records crossing repository boundaries."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from app.domain.enums import GenerationStatus, MessageRole, TurnStatus


class Record(BaseModel):
    """Reject unknown storage fields and prevent accidental record mutation."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class Corpus(Record):
    """Identify a knowledge base and its authoritative published generation."""

    id: UUID
    name: str
    active_generation_id: UUID | None
    created_at: datetime


class Generation(Record):
    """Describe a fingerprinted immutable publication candidate."""

    id: UUID
    corpus_id: UUID
    fingerprint: str
    collection_name: str
    status: GenerationStatus
    created_at: datetime
    published_at: datetime | None


class GenerationScope(Record):
    """Require explicit corpus and generation scope for all source reads."""

    corpus_id: UUID
    generation_id: UUID


class Document(GenerationScope):
    """Retain exact source bytes together with a canonical text projection."""

    id: UUID
    document_id: str
    version: str
    title: str
    status: str
    authority: str
    effective_from: datetime
    effective_to: datetime | None
    raw_bytes: bytes
    canonical_text: str
    content_hash: str
    created_at: datetime


class Section(GenerationScope):
    """Locate an exact section in one retained document version."""

    id: UUID
    document_row_id: UUID
    anchor: str
    ordinal: int
    start_offset: int
    end_offset: int


class Chunk(GenerationScope):
    """Locate a deterministic child or parent chunk within its source span."""

    id: UUID
    document_row_id: UUID
    section_id: UUID
    parent_chunk_id: UUID | None
    kind: str
    start_offset: int
    end_offset: int
    text: str
    content_hash: str
    token_count: int
    created_at: datetime


class Session(Record):
    """Represent an authenticated session without exposing its token hash."""

    id: UUID
    client_id: str
    revision: int
    created_at: datetime
    last_activity_at: datetime
    idle_expires_at: datetime
    absolute_expires_at: datetime


class Turn(Record):
    """Persist a sequenced request and its exact replayable result."""

    id: UUID
    session_id: UUID
    client_turn_id: str
    request_hash: str
    sequence: int
    status: TurnStatus
    corpus_id: UUID | None
    generation_id: UUID | None
    response: JsonValue
    created_at: datetime
    completed_at: datetime | None


class Message(Record):
    """Preserve an append-only original message in a scoped turn."""

    id: UUID
    session_id: UUID
    turn_id: UUID
    role: MessageRole
    content: str
    created_at: datetime


class Summary(Record):
    """Retain a validated summary version without deleting original messages."""

    id: UUID
    session_id: UUID
    version: int
    covered_through_sequence: int
    schema_version: str
    content: JsonValue
    created_at: datetime


class IdempotencyRecord(Record):
    """Bind a client request key to one exact request and turn."""

    id: UUID
    session_id: UUID
    client_id: str
    key: str
    request_hash: str
    turn_id: UUID
    created_at: datetime


class IngestionRun(Record):
    """Record bounded ingestion progress separately from retained source rows."""

    id: UUID
    corpus_id: UUID
    generation_id: UUID | None
    status: str
    metrics: JsonValue
    created_at: datetime
    finished_at: datetime | None


class PromptVersion(Record):
    """Identify the exact prompt content used by an application release."""

    id: UUID
    name: str
    version: str
    content_hash: str
    created_at: datetime


class EvaluationRun(Record):
    """Persist evaluation provenance without mixing gold data with sources."""

    id: UUID
    corpus_id: UUID
    generation_id: UUID
    dataset_hash: str
    configuration: JsonValue
    metrics: JsonValue
    created_at: datetime


class EmbeddingCacheValue(Record):
    """Bind one exact embedding input identity to its validated dense vector."""

    model: str = Field(min_length=1)
    dimensions: int = Field(gt=0)
    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    vector: tuple[float, ...] = Field(min_length=1)


class EmbeddingCacheEntry(EmbeddingCacheValue):
    """Expose a durable embedding cache value with its creation timestamp."""

    created_at: datetime
