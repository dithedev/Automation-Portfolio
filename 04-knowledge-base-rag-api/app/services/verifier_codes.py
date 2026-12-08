"""Closed machine codes for verifier observability notes (not public DTOs)."""

from __future__ import annotations

from enum import StrEnum

from app.texts.answering import (
    VALIDATION_CITATION_INVALID,
    VALIDATION_CLAIM_INVALID,
    VALIDATION_NEW_EVIDENCE,
    VALIDATION_NUMBER_INVALID,
    VALIDATION_RELATED_ONLY,
    VALIDATION_STATUS_INVALID,
)

# Hard cap for candidate verifier codes before allowlist match.
_MAX_VERIFY_CODE_LEN = 64

VALIDATION_NOTE_CODES: frozenset[str] = frozenset(
    {
        VALIDATION_STATUS_INVALID,
        VALIDATION_CLAIM_INVALID,
        VALIDATION_CITATION_INVALID,
        VALIDATION_NUMBER_INVALID,
        VALIDATION_RELATED_ONLY,
        VALIDATION_NEW_EVIDENCE,
    }
)


class VerifierIssueCode(StrEnum):
    """Allowlisted verifier issue codes for content-free repair notes."""

    UNSUPPORTED_CLAIM = "unsupported_claim"
    NOT_APPLICABLE = "not_applicable"
    MISSED_EXCEPTION = "missed_exception"
    OVERGENERALIZATION = "overgeneralization"
    CONFLICTING_CLAIMS = "conflicting_claims"
    CRITICAL_INCOMPLETE = "critical_incomplete"
    UNCLASSIFIED = "unclassified"


_VERIFIER_TYPED_CODES: frozenset[str] = frozenset(
    code.value for code in VerifierIssueCode if code is not VerifierIssueCode.UNCLASSIFIED
)


def normalize_validation_code(raw: str) -> str | None:
    """Return an allowlisted validation code, or None when the token is unsafe."""
    if raw in VALIDATION_NOTE_CODES:
        return raw
    return None


def normalize_verify_code(raw: str) -> VerifierIssueCode:
    """Map a model-produced verifier code onto the closed allowlist.

    Unknown, empty, prose, multiline, oversized, or otherwise unsafe values become
    ``unclassified``. The original raw string is never returned.
    """
    if not isinstance(raw, str):
        return VerifierIssueCode.UNCLASSIFIED
    if not raw or len(raw) > _MAX_VERIFY_CODE_LEN:
        return VerifierIssueCode.UNCLASSIFIED
    if any(ch.isspace() for ch in raw):
        return VerifierIssueCode.UNCLASSIFIED
    if raw in _VERIFIER_TYPED_CODES:
        return VerifierIssueCode(raw)
    return VerifierIssueCode.UNCLASSIFIED
