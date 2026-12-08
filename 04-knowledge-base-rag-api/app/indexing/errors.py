"""Expose stable indexing failures without leaking provider response details."""

from __future__ import annotations

# Exact message constants that map to HTTP PROVIDER_ERROR (no substring matching).
_PROVIDER_FAILURE_MESSAGES = frozenset(
    {
        "Query analysis provider request failed.",
        "assessment_provider_failed",
        "answer_provider_failed",
        "verifier_provider_failed",
        "repair_provider_failed",
        "summary_provider_failed",
        "analysis_provider_failed",
    }
)


def _infer_index_validation_code(message: str) -> str | None:
    """Infer a stable API code from a known exact message; never substring-match."""
    if message == "SOURCE_GENERATION_EXPIRED":
        return "SOURCE_GENERATION_EXPIRED"
    if message in _PROVIDER_FAILURE_MESSAGES or message.endswith("_provider_failed"):
        return "PROVIDER_ERROR"
    return None


class EmbeddingError(Exception):
    """Base class for controlled dense-embedding failures."""


class EmbeddingInputError(EmbeddingError):
    """Reject input that cannot be sent under configured token limits."""


class EmbeddingProviderError(EmbeddingError):
    """Report an unavailable or unsuccessful external embedding provider."""


class EmbeddingValidationError(EmbeddingError):
    """Reject a malformed or unsafe provider response before indexing."""


class IndexValidationError(Exception):
    """Reject inconsistent point inputs or a malformed generation collection.

    Optional ``code`` drives HTTP mapping without parsing ``str(exc)``.
    """

    def __init__(self, message: str = "", *, code: str | None = None) -> None:
        """Retain a public message and optional typed API code."""
        super().__init__(message)
        self.code = code if code is not None else _infer_index_validation_code(message)


class IndexUnavailable(Exception):
    """Signal that the vector index transport or service is temporarily unavailable.

    Distinct from IndexValidationError so ask-path domain validation can map to
    HTTP 200 status=error while index outages propagate to HTTP 503.
    """


class IndexConflictError(Exception):
    """Reject attempts to overwrite an immutable generation collection."""


class IndexGenerationMismatch(Exception):
    """Fail closed when Qdrant and PostgreSQL disagree about the active generation."""
