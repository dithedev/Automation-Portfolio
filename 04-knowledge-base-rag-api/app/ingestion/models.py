"""Define immutable parser records before database persistence."""

from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.texts.ingestion import (
    CHUNKING_LIMITS_INVALID,
    EFFECTIVE_INTERVAL_INVALID,
    SOURCE_SPAN_ORDER_INVALID,
    TIMESTAMP_NOT_UTC,
    TOPIC_BLANK,
    TOPIC_DUPLICATE,
    VALUE_BLANK,
)


class SourceStatus(StrEnum):
    """Describe whether a source version is eligible for publication."""

    ACTIVE = "active"
    DRAFT = "draft"
    ARCHIVED = "archived"


class SourceAuthority(StrEnum):
    """Express precedence between normative and explanatory sources."""

    CANONICAL = "canonical"
    GUIDE = "guide"


class StructureType(StrEnum):
    """Classify source blocks for structure-aware chunking and reporting."""

    PARAGRAPH = "paragraph"
    LIST = "list"
    TABLE = "table"
    CODE = "code"
    BLOCKQUOTE = "blockquote"
    MIXED = "mixed"


class ChunkKind(StrEnum):
    """Distinguish retrieval children from section expansion parents."""

    PARENT = "parent"
    CHILD = "child"


class ParserRecord(BaseModel):
    """Reject unknown fields and prevent parser records from changing in place."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class FrontMatter(ParserRecord):
    """Represent the required metadata of one versioned Markdown source."""

    document_id: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    title: str = Field(min_length=1)
    language: str = Field(pattern=r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")
    version: str = Field(min_length=1)
    status: SourceStatus
    effective_from: datetime
    effective_to: datetime | None
    updated_at: datetime
    authority: SourceAuthority
    topics: tuple[str, ...] = Field(min_length=1)
    supersedes: str | None

    @field_validator("title", "version")
    @classmethod
    def nonblank(cls, value: str) -> str:
        """Reject values that contain only whitespace."""
        if not value.strip():
            raise ValueError(VALUE_BLANK)
        return value

    @field_validator("topics")
    @classmethod
    def normalized_topics(
        cls,
        value: tuple[str, ...],
    ) -> tuple[str, ...]:
        """Require distinct nonblank topics while preserving declared order."""
        if any(not topic.strip() for topic in value):
            raise ValueError(TOPIC_BLANK)

        if len(set(value)) != len(value):
            raise ValueError(TOPIC_DUPLICATE)

        return value

    @field_validator(
        "effective_from",
        "effective_to",
        "updated_at",
        mode="before",
    )
    @classmethod
    def parse_instant(cls, value: object) -> object:
        """Interpret YAML dates as midnight UTC and leave timestamps to Pydantic."""
        if isinstance(value, date) and not isinstance(value, datetime):
            return datetime.combine(
                value,
                datetime.min.time(),
                UTC,
            )

        return value

    @field_validator(
        "effective_from",
        "effective_to",
        "updated_at",
    )
    @classmethod
    def require_utc(
        cls,
        value: datetime | None,
    ) -> datetime | None:
        """Reject naive and non-UTC metadata timestamps."""
        if value is not None and (
            value.tzinfo is None or value.utcoffset() != UTC.utcoffset(value)
        ):
            raise ValueError(TIMESTAMP_NOT_UTC)

        return value

    @model_validator(mode="after")
    def valid_interval(self) -> Self:
        """Require a nonempty half-open effective interval."""
        if self.effective_to is not None and self.effective_to <= self.effective_from:
            raise ValueError(EFFECTIVE_INTERVAL_INVALID)

        return self


class SourceSpan(ParserRecord):
    """Locate exact canonical text with 1-based inclusive lines and exclusive offset."""

    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    start_offset: int = Field(ge=0)
    end_offset: int = Field(gt=0)

    @model_validator(mode="after")
    def ordered(self) -> Self:
        """Reject reversed or empty spans."""
        if self.end_line < self.start_line or self.end_offset <= self.start_offset:
            raise ValueError(SOURCE_SPAN_ORDER_INVALID)

        return self


class LinkReference(ParserRecord):
    """Retain a Markdown link label, target, and safety classification."""

    label: str
    target: str
    safe: bool
    external: bool


class MarkdownBlock(ParserRecord):
    """Retain one meaningful AST block and its exact source slice."""

    ordinal: int = Field(ge=0)
    structure_type: StructureType
    span: SourceSpan
    text: str = Field(min_length=1)
    links: tuple[LinkReference, ...] = ()
    is_exception: bool = False


class MarkdownSection(ParserRecord):
    """Group direct blocks below one heading without duplicating nested sections."""

    ordinal: int = Field(ge=0)
    heading: str = Field(min_length=1)
    heading_level: int = Field(ge=1, le=6)
    heading_path: tuple[str, ...] = Field(min_length=1)
    anchor: str = Field(min_length=1)
    span: SourceSpan
    blocks: tuple[MarkdownBlock, ...]


class ParsedDocument(ParserRecord):
    """Retain exact input alongside validated metadata and structural projections."""

    front_matter: FrontMatter
    raw_bytes: bytes
    canonical_text: str
    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    body_span: SourceSpan
    sections: tuple[MarkdownSection, ...] = Field(min_length=1)


class ChunkingConfig(ParserRecord):
    """Bound retrieval chunks while allowing a larger section parent."""

    target_tokens: int = Field(default=350, gt=0)
    soft_min_tokens: int = Field(default=100, gt=0)
    hard_max_tokens: int = Field(default=650, gt=0)
    overlap_tokens: int = Field(default=50, ge=0)
    parent_max_tokens: int = Field(default=2000, gt=0)

    @model_validator(mode="after")
    def ordered_limits(self) -> Self:
        """Reject configurations that cannot produce bounded chunks."""
        if not (
            self.overlap_tokens
            < self.soft_min_tokens
            <= self.target_tokens
            < self.hard_max_tokens
            <= self.parent_max_tokens
        ):
            raise ValueError(CHUNKING_LIMITS_INVALID)

        return self


class ChunkDraft(ParserRecord):
    """Represent a deterministic chunk before repository persistence."""

    id: UUID
    generation_id: UUID
    document_id: str
    document_version: str
    section_id: UUID
    section_anchor: str
    heading_path: tuple[str, ...]
    kind: ChunkKind
    parent_id: UUID | None
    previous_chunk_id: UUID | None = None
    next_chunk_id: UUID | None = None
    source_span: SourceSpan
    source_text: str = Field(min_length=1)
    embedding_text: str = Field(min_length=1)
    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    embedding_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    token_count: int = Field(gt=0)
    language: str
    authority: SourceAuthority
    effective_from: datetime
    effective_to: datetime | None
    topics: tuple[str, ...]
    structure_type: StructureType
    relation_targets: tuple[str, ...] = ()
    is_exception: bool = False
    used_fallback_split: bool = False


class ChunkedDocument(ParserRecord):
    """Return parents and linked children for one parsed source."""

    parents: tuple[ChunkDraft, ...]
    children: tuple[ChunkDraft, ...]
