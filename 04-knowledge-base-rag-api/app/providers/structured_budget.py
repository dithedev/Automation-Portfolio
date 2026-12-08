"""Bounded output-token recovery for typed structured-parse incompleteness.

Transport retries (`run_with_retries`) never expand max_output_tokens. When the
provider returns status=incomplete with IncompleteDetails.reason=max_output_tokens,
stages may perform exactly one re-parse at a raised budget. SCHEMA_FAILURE recovery
for analysis remains separate (existing A1) and shares this budget helper.
"""

from __future__ import annotations

from app.constants import (
    INCOMPLETE_REASON_MAX_OUTPUT_TOKENS,
    STRUCTURED_RETRY_TOKEN_CAP,
)
from app.failures import FailureReason, StructuredFailure


def retry_token_budget(base: int, *, cap: int = STRUCTURED_RETRY_TOKEN_CAP) -> int:
    """Raise the output budget once for a typed structured-output recovery."""
    return min(max(int(base) * 2, int(base) + 700), int(cap))


def is_max_output_tokens_incomplete(exc: BaseException) -> bool:
    """True only for OUTPUT_INCOMPLETE with incomplete_reason=max_output_tokens."""
    if not isinstance(exc, StructuredFailure):
        return False
    if exc.info.reason is not FailureReason.OUTPUT_INCOMPLETE:
        return False
    return exc.info.incomplete_reason == INCOMPLETE_REASON_MAX_OUTPUT_TOKENS
