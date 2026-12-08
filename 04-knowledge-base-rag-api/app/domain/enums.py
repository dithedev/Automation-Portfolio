"""Define persisted lifecycle values independently of storage libraries."""

from enum import StrEnum


class GenerationStatus(StrEnum):
    """Describe the controlled lifecycle of an index generation.

    ``validated`` is the persistence name for ready-pending-activation.
    """

    BUILDING = "building"
    VALIDATED = "validated"
    PUBLISHED = "published"
    RETIRED = "retired"
    FAILED = "failed"


class TurnStatus(StrEnum):
    """Describe whether a conversation turn can be replayed."""

    PENDING = "pending"
    COMPLETED = "completed"
    FAILED = "failed"


class MessageRole(StrEnum):
    """Identify original user input and persisted assistant output."""

    USER = "user"
    ASSISTANT = "assistant"


class AnswerStatus(StrEnum):
    """Describe the published outcome of one grounded answer attempt."""

    ANSWERED = "answered"
    PARTIAL = "partial"
    ABSTAINED = "abstained"
    CLARIFICATION = "clarification"
    CONFLICT = "conflict"
    INTERACTION = "interaction"
    ERROR = "error"
