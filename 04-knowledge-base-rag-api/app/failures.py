"""Typed application failures for safe soft-ERROR observability.

This module is independent of indexing errors. StructuredFailure must not
subclass IndexValidationError. Callers branch on ``exc.info`` fields, never on
``str(exc)`` for control flow, API payloads, or trace metadata.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from app.texts.answering import (
    ANSWER_PROVIDER_FAILED,
    ASSESSMENT_ALLOWLIST_INVALID,
    ASSESSMENT_PROVIDER_FAILED,
    REPAIR_PROVIDER_FAILED,
    VERIFIER_PROVIDER_FAILED,
)
from app.texts.understanding import ANALYSIS_PROVIDER_FAILED
from app.understanding.codes import AnalysisStructureCode


class FailureStage(StrEnum):
    """Pipeline or provider stage where a typed failure was recorded."""

    PROVIDER = "provider"
    ANALYSIS = "analysis"
    RETRIEVAL = "retrieval"
    ASSESSMENT = "assessment"
    ANSWER = "answer"
    VERIFIER = "verifier"
    REPAIR = "repair"
    RECOVERY = "recovery"
    SUMMARY = "summary"


class FailureReason(StrEnum):
    """Stable machine reason codes for operator traces (not user prose)."""

    TRANSPORT_TIMEOUT = "transport_timeout"
    CONNECTION_FAILURE = "connection_failure"
    RATE_LIMIT = "rate_limit"
    PROVIDER_5XX = "provider_5xx"
    AUTHENTICATION = "authentication"
    INVALID_REQUEST = "invalid_request"
    QUOTA = "quota"
    OUTPUT_INCOMPLETE = "output_incomplete"
    PARSED_ABSENT = "parsed_absent"
    SCHEMA_FAILURE = "schema_failure"
    ALLOWLIST_INVALID = "allowlist_invalid"
    DOMAIN_INVARIANT = "domain_invariant"
    PROVIDER_FAILED = "provider_failed"
    INTERNAL = "internal"


# Typed IncompleteDetails.reason values that may trigger one physical retry.
# Installed SDK: Optional[Literal['max_output_tokens', 'content_filter']].
# Broader docs may also list max_messages / steered. None are transient today.
STRUCTURED_TRANSIENT_RETRY_REASONS: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class StructuredFailureInfo:
    """Safe machine fields for a typed failure (no prompts, evidence, or secrets)."""

    stage: FailureStage
    reason: FailureReason
    retryable: bool
    provider_attempts: int | None = None
    provider_retries: int | None = None
    logical_call_id: str | None = None
    incomplete_reason: str | None = None


class ApplicationFailure(Exception):
    """Root for application-owned failures distinct from indexing transport errors."""


class StructuredFailure(ApplicationFailure):
    """Carry typed failure metadata without leaking provider or evidence content."""

    def __init__(self, info: StructuredFailureInfo) -> None:
        """Retain structured info; string form is the machine reason only."""
        self.info = info
        super().__init__(info.reason.value)

    @property
    def stage(self) -> FailureStage:
        """Return the recorded failure stage."""
        return self.info.stage

    @property
    def reason(self) -> FailureReason:
        """Return the recorded machine reason code."""
        return self.info.reason

    @property
    def retryable(self) -> bool:
        """Return whether the failure is classified as potentially retryable."""
        return self.info.retryable

    @property
    def provider_attempts(self) -> int | None:
        """Return the actual provider attempt count when known."""
        return self.info.provider_attempts

    @property
    def provider_retries(self) -> int | None:
        """Return the actual provider retry count when known."""
        return self.info.provider_retries


def structured_failure(
    *,
    stage: FailureStage,
    reason: FailureReason,
    retryable: bool,
    provider_attempts: int | None = None,
    provider_retries: int | None = None,
    logical_call_id: str | None = None,
    incomplete_reason: str | None = None,
) -> StructuredFailure:
    """Build a StructuredFailure with explicit typed fields."""
    retries = provider_retries
    if retries is None and provider_attempts is not None and provider_attempts >= 1:
        retries = max(0, provider_attempts - 1)
    return StructuredFailure(
        StructuredFailureInfo(
            stage=stage,
            reason=reason,
            retryable=retryable,
            provider_attempts=provider_attempts,
            provider_retries=retries,
            logical_call_id=logical_call_id,
            incomplete_reason=incomplete_reason,
        )
    )


def recontextualize_failure(
    failure: StructuredFailure,
    stage: FailureStage,
) -> StructuredFailure:
    """Copy a provider failure into a service stage without altering other fields."""
    info = failure.info
    if info.stage is stage:
        return failure
    return StructuredFailure(
        StructuredFailureInfo(
            stage=stage,
            reason=info.reason,
            retryable=info.retryable,
            provider_attempts=info.provider_attempts,
            provider_retries=info.provider_retries,
            logical_call_id=info.logical_call_id,
            incomplete_reason=info.incomplete_reason,
        )
    )


def is_structured_transient_retry(failure: StructuredFailure) -> bool:
    """Return True only for PROVIDER-stage failures with an allowlisted transient reason.

    The allowlist holds IncompleteDetails.reason strings. It is empty until the
    SDK exposes a typed transient incomplete reason. ``OUTPUT_INCOMPLETE`` alone
    is never sufficient for retry.
    """
    info = failure.info
    if info.stage is not FailureStage.PROVIDER:
        return False
    if not info.retryable:
        return False
    if not STRUCTURED_TRANSIENT_RETRY_REASONS:
        return False
    return info.reason is FailureReason.OUTPUT_INCOMPLETE


# Exact constant equality only - transitional compatibility for legacy raises.
_LEGACY_MESSAGE_TO_REASON: dict[str, tuple[FailureReason, bool]] = {
    ANALYSIS_PROVIDER_FAILED: (FailureReason.PROVIDER_FAILED, False),
    ASSESSMENT_PROVIDER_FAILED: (FailureReason.PROVIDER_FAILED, False),
    ASSESSMENT_ALLOWLIST_INVALID: (FailureReason.ALLOWLIST_INVALID, False),
    ANSWER_PROVIDER_FAILED: (FailureReason.PROVIDER_FAILED, False),
    VERIFIER_PROVIDER_FAILED: (FailureReason.PROVIDER_FAILED, False),
    REPAIR_PROVIDER_FAILED: (FailureReason.PROVIDER_FAILED, False),
    **{code.value: (FailureReason.DOMAIN_INVARIANT, False) for code in AnalysisStructureCode},
}


def map_legacy_index_validation_message(
    message: str,
    *,
    stage: FailureStage,
) -> StructuredFailure:
    """Map a known legacy IndexValidationError message by exact constant equality.

    This is a transitional compatibility helper, not the primary raise path.
    Unknown messages become INTERNAL / non-retryable.
    """
    mapped = _LEGACY_MESSAGE_TO_REASON.get(message)
    if mapped is None:
        return structured_failure(
            stage=stage,
            reason=FailureReason.INTERNAL,
            retryable=False,
        )
    reason, retryable = mapped
    return structured_failure(stage=stage, reason=reason, retryable=retryable)
