"""HTTP request and response contracts for ask, sources, and sessions."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.constants import ASK_QUESTION_MAX_CHARS


class ApiRecord(BaseModel):
    """Reject unknown fields on public API payloads."""

    model_config = ConfigDict(extra="forbid")


class AskRequest(ApiRecord):
    """Accept a grounded question with optional session idempotency fields."""

    question: str = Field(min_length=1, max_length=ASK_QUESTION_MAX_CHARS)
    answer_language: str = Field(default="auto", min_length=2, max_length=32)
    session_id: UUID | None = None
    client_turn_id: str | None = Field(default=None, min_length=1, max_length=128)
    expected_revision: int | None = Field(default=None, ge=0)


class SourceSpan(ApiRecord):
    """Expose one inclusive character span inside a cited excerpt."""

    start_offset: int = Field(ge=0)
    end_offset: int = Field(gt=0)


class ApiClaim(ApiRecord):
    """Publish one claim with backend source label references."""

    claim_id: str
    text: str
    source_ids: list[str] = Field(default_factory=list)


class ApiSource(ApiRecord):
    """Publish one knowledge citation with a stable source URL."""

    source_id: str
    document_id: str
    title: str = ""
    heading: str = ""
    document_version: str = ""
    source_spans: list[SourceSpan] = Field(default_factory=list)
    excerpt: str
    score: float | None = None
    score_type: str | None = None
    url: str


class HistorySource(ApiRecord):
    """Publish one conversation-history citation labeled H1..Hn."""

    source_id: str
    message_id: UUID
    turn_id: UUID | None = None
    role: str
    sequence: int = 0
    excerpt: str


class SessionInfo(ApiRecord):
    """Return session identity and revision after a conversational turn."""

    session_id: UUID
    revision: int
    client_turn_id: str | None = None


class AskResponse(ApiRecord):
    """Public ask response with claims, citations, coverage, and optional session info."""

    request_id: str
    status: str
    answer: str
    grounded: bool
    coverage: str
    claims: list[ApiClaim] = Field(default_factory=list)
    sources: list[ApiSource] = Field(default_factory=list)
    history_sources: list[HistorySource] = Field(default_factory=list)
    unanswered_parts: list[str] = Field(default_factory=list)
    clarification_question: str | None = None
    reason_code: str | None = None
    interpreted_question: str | None = None
    detected_language: str = "en"
    answer_language: str = "en"
    language_support_level: Literal["evaluated", "best_effort"] = "evaluated"
    index_generation: str | None = None
    model_profile: str = "balanced"
    session: SessionInfo | None = None


class ReadyResponse(ApiRecord):
    """Describe readiness without asserting provider availability."""

    status: Literal["ready", "not_ready"]
    database: bool
    active_generation: bool
    qdrant_alias: bool
    detail: str | None = None


class SourceListItem(ApiRecord):
    """Summarize one active document for the sources catalog."""

    document_id: str
    title: str
    version: str
    authority: str
    status: str


class SourceListResponse(ApiRecord):
    """Return a paginated page of active documents."""

    items: list[SourceListItem]
    next_cursor: str | None = None
    generation_id: UUID


class SourceDocumentResponse(ApiRecord):
    """Return sanitized canonical source text for one retained document."""

    document_id: str
    title: str
    version: str
    generation_id: UUID
    content_type: Literal["text/markdown", "text/plain"] = "text/markdown"
    content: str


class CreateSessionResponse(ApiRecord):
    """Return a new opaque session token exactly once."""

    session_id: UUID
    token: str
    revision: int
    idle_expires_at: str
    absolute_expires_at: str


class SessionMessage(ApiRecord):
    """Expose one transcript message without leaking foreign sessions."""

    message_id: UUID
    turn_id: UUID
    role: str
    content: str
    created_at: str


class SessionMessagesResponse(ApiRecord):
    """Return owned session messages in transcript order."""

    session_id: UUID
    revision: int
    messages: list[SessionMessage]


class DeleteSessionResponse(ApiRecord):
    """Confirm session deletion."""

    deleted: bool


# Keep Any available for typed JSON replay payloads in services.
JsonDict = dict[str, Any]
