"""Unit tests for deadline-bounded provider retries with a fake clock."""

import pytest

from app.failures import (
    STRUCTURED_TRANSIENT_RETRY_REASONS,
    FailureReason,
    FailureStage,
    StructuredFailure,
    is_structured_transient_retry,
    structured_failure,
)
from app.providers.retry import (
    DeadlineClock,
    DeadlineExceededError,
    compute_backoff_seconds,
    is_retryable_openai_error,
    is_retryable_provider_error,
    run_with_retries,
)


class _FakeRateLimit(Exception):
    """Stand-in retryable error used without importing OpenAI subclasses."""


def test_compute_backoff_respects_cap_and_retry_after() -> None:
    """Backoff grows then caps; Retry-After overrides the exponential base."""
    assert compute_backoff_seconds(1, base=0.25, maximum=2.0, jitter=0.0) == 0.25
    assert compute_backoff_seconds(4, base=0.25, maximum=2.0, jitter=0.0) == 2.0
    assert compute_backoff_seconds(1, base=0.25, maximum=2.0, jitter=0.0, retry_after=1.5) == 1.5


def test_deadline_clock_remaining() -> None:
    """Fake clock advances and reports remaining budget."""
    ticks = {"t": 0.0}

    def _now() -> float:
        """Return the synthetic monotonic clock value for this fixture."""
        return ticks["t"]

    clock = DeadlineClock(deadline_seconds=10.0, _now=_now)
    clock.start()
    assert clock.remaining() == 10.0
    ticks["t"] = 7.0
    assert clock.remaining() == 3.0
    ticks["t"] = 11.0
    assert clock.expired() is True


@pytest.mark.asyncio
async def test_run_with_retries_succeeds_on_second_attempt() -> None:
    """Retryable failures are retried once inside the deadline."""
    calls = {"n": 0}
    sleeps: list[float] = []

    async def _op() -> str:
        """Fail once with a retryable error, then succeed on the next call."""
        calls["n"] += 1
        if calls["n"] == 1:
            raise _FakeRateLimit("retry me")
        return "ok"

    async def _sleep(delay: float) -> None:
        """Record backoff delays without waiting during the unit test."""
        sleeps.append(delay)

    result = await run_with_retries(
        _op,
        max_attempts=2,
        sleep=_sleep,
        is_retryable=lambda error: isinstance(error, _FakeRateLimit),
    )
    assert result == "ok"
    assert calls["n"] == 2
    assert sleeps


@pytest.mark.asyncio
async def test_run_with_retries_aborts_when_deadline_exhausted() -> None:
    """No further attempt runs after the deadline clock expires."""
    ticks = {"t": 0.0}
    clock = DeadlineClock(deadline_seconds=1.0, _now=lambda: ticks["t"])
    clock.start()
    ticks["t"] = 2.0

    async def _op() -> str:
        """Should never run once the deadline clock is already exhausted."""
        return "never"

    with pytest.raises(DeadlineExceededError):
        await run_with_retries(_op, clock=clock, max_attempts=2)


def test_invalid_key_not_retryable_heuristic() -> None:
    """Non-OpenAI placeholders still classify via helper defaults."""
    assert is_retryable_openai_error(RuntimeError("nope")) is False


def test_structured_incomplete_not_retryable_via_provider_classifier() -> None:
    """Empty structured allowlist → OUTPUT_INCOMPLETE never expands retries."""
    assert STRUCTURED_TRANSIENT_RETRY_REASONS == frozenset()
    failure = structured_failure(
        stage=FailureStage.PROVIDER,
        reason=FailureReason.OUTPUT_INCOMPLETE,
        retryable=False,
        provider_attempts=1,
    )
    assert is_structured_transient_retry(failure) is False
    assert is_retryable_provider_error(failure) is False
    # Even a forced retryable flag is insufficient without allowlist membership.
    forced = structured_failure(
        stage=FailureStage.PROVIDER,
        reason=FailureReason.OUTPUT_INCOMPLETE,
        retryable=True,
        provider_attempts=1,
    )
    assert is_structured_transient_retry(forced) is False
    assert is_retryable_provider_error(forced) is False


@pytest.mark.asyncio
async def test_run_with_retries_does_not_retry_structured_incomplete() -> None:
    """Structured incomplete failures exhaust after one attempt under default classifier."""
    calls = {"n": 0}

    async def _op() -> str:
        """Raise a non-retryable structured incomplete on every call."""
        calls["n"] += 1
        raise structured_failure(
            stage=FailureStage.PROVIDER,
            reason=FailureReason.OUTPUT_INCOMPLETE,
            retryable=False,
            provider_attempts=calls["n"],
        )

    async def _sleep(_delay: float) -> None:
        """No-op sleeper so the test never waits on backoff."""
        return None

    with pytest.raises(StructuredFailure) as caught:
        await run_with_retries(_op, max_attempts=2, sleep=_sleep)
    assert calls["n"] == 1
    assert caught.value.info.provider_attempts == 1
    assert caught.value.info.provider_retries == 0
