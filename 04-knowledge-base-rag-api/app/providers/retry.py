"""Own deadline-bounded provider retries with backoff and jitter."""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAIError, RateLimitError

from app.constants import (
    PROVIDER_MAX_PHYSICAL_ATTEMPTS,
    PROVIDER_RETRY_BASE_SECONDS,
    PROVIDER_RETRY_MAX_SECONDS,
)
from app.failures import StructuredFailure, is_structured_transient_retry
from app.texts.api import ERROR_DEADLINE_EXHAUSTED


@dataclass(slots=True)
class DeadlineClock:
    """Track remaining wall-clock budget for one request."""

    deadline_seconds: float
    started_at: float | None = None
    _now: Callable[[], float] | None = None

    def start(self) -> None:
        """Mark the request start using the configured clock."""
        self.started_at = self.now()

    def now(self) -> float:
        """Return the current clock reading."""
        if self._now is not None:
            return self._now()
        return time.monotonic()

    def remaining(self) -> float:
        """Seconds left before the hard request deadline."""
        if self.started_at is None:
            return max(0.0, self.deadline_seconds)
        elapsed = self.now() - self.started_at
        return max(0.0, self.deadline_seconds - elapsed)

    def expired(self) -> bool:
        """Return True when no usable deadline remains."""
        return self.remaining() <= 0.0


class DeadlineExceededError(TimeoutError):
    """Signal that the request deadline was exhausted before a call completed."""


def is_retryable_openai_error(error: BaseException) -> bool:
    """Classify OpenAI SDK failures that may be retried within a deadline."""
    if isinstance(error, (APITimeoutError, APIConnectionError, RateLimitError)):
        return True
    if isinstance(error, APIStatusError):
        return error.status_code in {408, 429, 500, 502, 503, 504}
    if isinstance(error, OpenAIError):
        text = str(error).lower()
        if "invalid_api_key" in text or "insufficient_quota" in text:
            return False
        return "timeout" in text or "connection" in text
    return False


def is_retryable_provider_error(error: BaseException) -> bool:
    """Combine transport OpenAI retries with the structured transient allowlist.

    Structured incomplete failures are retryable only when
    ``is_structured_transient_retry`` is true. That allowlist is empty for the
    current OpenAI IncompleteDetails.reason literals.
    """
    if isinstance(error, StructuredFailure):
        return is_structured_transient_retry(error)
    return is_retryable_openai_error(error)


def retry_after_seconds(error: BaseException) -> float | None:
    """Read Retry-After when the provider surfaces it."""
    headers = getattr(error, "headers", None) or getattr(error, "response", None)
    if headers is None:
        return None
    raw = None
    if hasattr(headers, "get"):
        raw = headers.get("retry-after") or headers.get("Retry-After")
    if raw is None and hasattr(headers, "headers"):
        raw = headers.headers.get("retry-after") or headers.headers.get("Retry-After")
    if raw is None:
        return None
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return None


def compute_backoff_seconds(
    attempt: int,
    *,
    base: float = PROVIDER_RETRY_BASE_SECONDS,
    maximum: float = PROVIDER_RETRY_MAX_SECONDS,
    jitter: float | None = None,
    retry_after: float | None = None,
) -> float:
    """Bounded exponential backoff with optional jitter and Retry-After override."""
    if retry_after is not None:
        delay = min(maximum, max(0.0, retry_after))
    else:
        delay = min(maximum, base * (2 ** max(0, attempt - 1)))
    if jitter is None:
        jitter = random.uniform(0.0, delay * 0.25)
    return min(maximum, max(0.0, delay + jitter))


async def run_with_retries[T](
    operation: Callable[[], Awaitable[T]],
    *,
    clock: DeadlineClock | None = None,
    max_attempts: int = PROVIDER_MAX_PHYSICAL_ATTEMPTS,
    sleep: Callable[[float], Awaitable[None]] | None = None,
    is_retryable: Callable[[BaseException], bool] = is_retryable_provider_error,
    attempt_count: list[int] | None = None,
) -> T:
    """Execute one logical call with at most max_attempts physical tries.

    When ``attempt_count`` is provided, it is updated in place with the actual
    physical attempt number after each try. Retry count, conditions, and backoff
    are unchanged by this observability hook.
    """
    sleeper = sleep or asyncio.sleep
    attempts = max(1, max_attempts)
    last_error: BaseException | None = None
    for attempt in range(1, attempts + 1):
        if attempt_count is not None:
            attempt_count.clear()
            attempt_count.append(attempt)
        if clock is not None and clock.expired():
            raise DeadlineExceededError(ERROR_DEADLINE_EXHAUSTED)
        try:
            return await operation()
        except BaseException as error:  # noqa: BLE001 - classify then re-raise
            last_error = error
            if attempt >= attempts or not is_retryable(error):
                raise
            if clock is not None and clock.expired():
                raise DeadlineExceededError(ERROR_DEADLINE_EXHAUSTED) from error
            delay = compute_backoff_seconds(
                attempt,
                retry_after=retry_after_seconds(error),
            )
            if clock is not None and delay > clock.remaining():
                raise DeadlineExceededError(ERROR_DEADLINE_EXHAUSTED) from error
            await sleeper(delay)
    assert last_error is not None
    raise last_error
