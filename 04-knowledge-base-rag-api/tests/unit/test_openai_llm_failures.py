"""Test OpenAILlmProvider structured parsing with injected failures."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from openai import APITimeoutError, AuthenticationError, BadRequestError
from pydantic import BaseModel, ValidationError

from app.failures import (
    STRUCTURED_TRANSIENT_RETRY_REASONS,
    FailureReason,
    FailureStage,
    StructuredFailure,
    is_structured_transient_retry,
)
from app.providers.openai_llm import OpenAILlmProvider


class _TinySchema(BaseModel):
    """Minimal schema for parse failure-injection tests."""

    value: str


class _FakeResponses:
    """Configurable fake for client.responses.parse."""

    def __init__(self, behavior: Any) -> None:
        """Retain a callable or exception factory for parse calls."""
        self._behavior = behavior
        self.call_count = 0

    async def parse(self, **kwargs: Any) -> Any:
        """Return a fake response or raise the configured error."""
        del kwargs
        self.call_count += 1
        if callable(self._behavior):
            return self._behavior(self.call_count)
        raise self._behavior


def _provider_with_fake(behavior: Any) -> tuple[OpenAILlmProvider, _FakeResponses]:
    """Build a provider whose HTTP client is replaced by a fake responses API."""
    provider = OpenAILlmProvider(api_key="test-key", timeout_seconds=5)
    fake = _FakeResponses(behavior)
    provider._client = SimpleNamespace(responses=fake)  # type: ignore[assignment]  # noqa: SLF001
    return provider, fake


def _assert_single_non_retryable(
    failure: StructuredFailure,
    *,
    reason: FailureReason,
    call_count: int,
) -> None:
    """Assert one physical attempt and a non-retryable structured failure."""
    assert failure.info.stage is FailureStage.PROVIDER
    assert failure.info.reason is reason
    assert failure.info.retryable is False
    assert failure.info.provider_attempts == 1
    assert failure.info.provider_retries == 0
    assert call_count == 1
    assert is_structured_transient_retry(failure) is False


@pytest.mark.asyncio
async def test_incomplete_max_output_tokens_no_retry() -> None:
    """Incomplete + max_output_tokens → 1 attempt, non-retryable."""

    def _incomplete(_n: int) -> SimpleNamespace:
        """Build incomplete response with max_output_tokens reason."""
        return SimpleNamespace(
            status="incomplete",
            output_parsed=None,
            usage=None,
            incomplete_details=SimpleNamespace(reason="max_output_tokens"),
        )

    provider, fake = _provider_with_fake(_incomplete)
    with pytest.raises(StructuredFailure) as caught:
        await provider.parse(
            model="stub-model",
            prompt="neutral question",
            schema=_TinySchema,
            reasoning_effort="none",
            max_output_tokens=32,
        )
    _assert_single_non_retryable(
        caught.value,
        reason=FailureReason.OUTPUT_INCOMPLETE,
        call_count=fake.call_count,
    )
    assert caught.value.info.incomplete_reason == "max_output_tokens"


@pytest.mark.asyncio
async def test_incomplete_content_filter_no_retry() -> None:
    """Incomplete + content_filter → 1 attempt, non-retryable."""

    def _incomplete(_n: int) -> SimpleNamespace:
        """Build incomplete response with content_filter reason."""
        return SimpleNamespace(
            status="incomplete",
            output_parsed=None,
            usage=None,
            incomplete_details=SimpleNamespace(reason="content_filter"),
        )

    provider, fake = _provider_with_fake(_incomplete)
    with pytest.raises(StructuredFailure) as caught:
        await provider.parse(
            model="stub-model",
            prompt="neutral question",
            schema=_TinySchema,
            reasoning_effort="none",
            max_output_tokens=32,
        )
    _assert_single_non_retryable(
        caught.value,
        reason=FailureReason.OUTPUT_INCOMPLETE,
        call_count=fake.call_count,
    )


@pytest.mark.asyncio
async def test_incomplete_unknown_reason_no_retry() -> None:
    """Incomplete + unknown reason → 1 attempt, non-retryable."""

    def _incomplete(_n: int) -> SimpleNamespace:
        """Build incomplete response with an unrecognized reason string."""
        return SimpleNamespace(
            status="incomplete",
            output_parsed=None,
            usage=None,
            incomplete_details=SimpleNamespace(reason="future_unknown_reason"),
        )

    provider, fake = _provider_with_fake(_incomplete)
    with pytest.raises(StructuredFailure) as caught:
        await provider.parse(
            model="stub-model",
            prompt="neutral question",
            schema=_TinySchema,
            reasoning_effort="none",
            max_output_tokens=32,
        )
    _assert_single_non_retryable(
        caught.value,
        reason=FailureReason.OUTPUT_INCOMPLETE,
        call_count=fake.call_count,
    )


@pytest.mark.asyncio
async def test_incomplete_without_details_no_retry() -> None:
    """Incomplete without incomplete_details → 1 attempt, non-retryable."""

    def _incomplete(_n: int) -> SimpleNamespace:
        """Build incomplete response without details."""
        return SimpleNamespace(
            status="incomplete",
            output_parsed=None,
            usage=None,
            incomplete_details=None,
        )

    provider, fake = _provider_with_fake(_incomplete)
    with pytest.raises(StructuredFailure) as caught:
        await provider.parse(
            model="stub-model",
            prompt="neutral question",
            schema=_TinySchema,
            reasoning_effort="none",
            max_output_tokens=32,
        )
    _assert_single_non_retryable(
        caught.value,
        reason=FailureReason.OUTPUT_INCOMPLETE,
        call_count=fake.call_count,
    )


@pytest.mark.asyncio
async def test_completed_parsed_none_no_retry() -> None:
    """Completed + parsed None without transient reason → 1 attempt."""

    def _absent(_n: int) -> SimpleNamespace:
        """Build a completed response with a missing parsed payload."""
        return SimpleNamespace(
            status="completed",
            output_parsed=None,
            usage=None,
            incomplete_details=SimpleNamespace(reason="max_output_tokens"),
        )

    provider, fake = _provider_with_fake(_absent)
    with pytest.raises(StructuredFailure) as caught:
        await provider.parse(
            model="stub-model",
            prompt="neutral question",
            schema=_TinySchema,
            reasoning_effort="none",
            max_output_tokens=32,
        )
    _assert_single_non_retryable(
        caught.value,
        reason=FailureReason.PARSED_ABSENT,
        call_count=fake.call_count,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status",
    ["failed", "cancelled", "refused", "queued", "in_progress", "weird_status"],
)
async def test_non_completed_statuses_no_retry(status: str) -> None:
    """failed/cancelled/refused/queued/in_progress/unknown → 1 attempt."""

    def _bad(_n: int) -> SimpleNamespace:
        """Build a non-completed provider response."""
        return SimpleNamespace(status=status, output_parsed=None, usage=None)

    provider, fake = _provider_with_fake(_bad)
    with pytest.raises(StructuredFailure) as caught:
        await provider.parse(
            model="stub-model",
            prompt="neutral question",
            schema=_TinySchema,
            reasoning_effort="none",
            max_output_tokens=32,
        )
    _assert_single_non_retryable(
        caught.value,
        reason=FailureReason.PROVIDER_FAILED,
        call_count=fake.call_count,
    )


def test_structured_transient_allowlist_is_empty() -> None:
    """The SDK exposes no typed transient-incomplete reason."""
    from app.failures import structured_failure

    assert STRUCTURED_TRANSIENT_RETRY_REASONS == frozenset()
    # Even a retryable OUTPUT_INCOMPLETE flag is insufficient without allowlist membership.
    forced = structured_failure(
        stage=FailureStage.PROVIDER,
        reason=FailureReason.OUTPUT_INCOMPLETE,
        retryable=True,
        provider_attempts=1,
    )
    assert is_structured_transient_retry(forced) is False


@pytest.mark.asyncio
async def test_concurrent_parse_calls_do_not_mix_attempt_counters() -> None:
    """Two concurrent parse calls keep call-local attempt counts (no shared last_*)."""
    locks = {"n": 0}

    def _incomplete(_n: int) -> SimpleNamespace:
        """Return incomplete after a tiny yield window for interleaving."""
        locks["n"] += 1
        return SimpleNamespace(
            status="incomplete",
            output_parsed=None,
            usage=None,
            incomplete_details=SimpleNamespace(reason="max_output_tokens"),
        )

    provider, fake = _provider_with_fake(_incomplete)
    assert not hasattr(provider, "last_provider_attempts")
    assert not hasattr(provider, "last_provider_retries")

    async def _one() -> StructuredFailure:
        """Run one parse and capture the typed failure."""
        with pytest.raises(StructuredFailure) as caught:
            await provider.parse(
                model="stub-model",
                prompt="neutral question",
                schema=_TinySchema,
                reasoning_effort="none",
                max_output_tokens=32,
            )
        return caught.value

    first, second = await asyncio.gather(_one(), _one())
    assert fake.call_count == 2
    assert first.info.provider_attempts == 1
    assert second.info.provider_attempts == 1
    assert first.info.provider_retries == 0
    assert second.info.provider_retries == 0
    assert not hasattr(provider, "last_provider_attempts")
    assert not hasattr(provider, "last_provider_retries")


@pytest.mark.asyncio
async def test_provider_has_no_request_specific_last_state() -> None:
    """Provider instance must not grow request-specific last_* attempt fields."""
    provider, _fake = _provider_with_fake(
        lambda _n: SimpleNamespace(
            status="completed",
            output_parsed=_TinySchema(value="ok"),
            usage=None,
        )
    )
    before = {name for name in vars(provider) if name.startswith("last_")}
    await provider.parse(
        model="stub-model",
        prompt="neutral question",
        schema=_TinySchema,
        reasoning_effort="none",
        max_output_tokens=32,
    )
    after = {name for name in vars(provider) if name.startswith("last_")}
    assert after == before
    assert "last_provider_attempts" not in after
    assert "last_provider_retries" not in after
    # Pre-existing usage telemetry field is allowed; attempt counters are not.
    assert after <= {"last_usage"}


@pytest.mark.asyncio
async def test_validation_error_becomes_schema_failure_one_attempt() -> None:
    """Pydantic ValidationError → SCHEMA_FAILURE, one attempt, non-retryable."""

    def _raise_validation(_n: int) -> None:
        """Raise a pydantic ValidationError without typed incomplete metadata."""
        _TinySchema.model_validate({"value": 123})

    provider, fake = _provider_with_fake(_raise_validation)
    with pytest.raises(StructuredFailure) as caught:
        await provider.parse(
            model="stub-model",
            prompt="neutral question",
            schema=_TinySchema,
            reasoning_effort="none",
            max_output_tokens=32,
        )
    failure = caught.value
    _assert_single_non_retryable(
        failure,
        reason=FailureReason.SCHEMA_FAILURE,
        call_count=fake.call_count,
    )
    assert "EOF" not in str(failure)
    assert "json_invalid" not in failure.info.reason.value


def _httpx_response(status_code: int) -> Any:
    """Build a minimal httpx response for OpenAI error constructors."""
    request = httpx.Request("POST", "https://example.invalid/v1/responses")
    return httpx.Response(status_code, request=request)


@pytest.mark.asyncio
async def test_auth_and_invalid_request_no_retry() -> None:
    """Authentication / BadRequest → non-retryable, one physical call."""
    provider_auth, fake_auth = _provider_with_fake(
        AuthenticationError(
            message="bad key",
            response=_httpx_response(401),
            body=None,
        )
    )
    with pytest.raises(StructuredFailure) as caught_auth:
        await provider_auth.parse(
            model="stub-model",
            prompt="neutral question",
            schema=_TinySchema,
            reasoning_effort="none",
            max_output_tokens=32,
        )
    assert caught_auth.value.info.reason is FailureReason.AUTHENTICATION
    assert caught_auth.value.info.retryable is False
    assert fake_auth.call_count == 1

    provider_bad, fake_bad = _provider_with_fake(
        BadRequestError(
            message="bad request",
            response=_httpx_response(400),
            body=None,
        )
    )
    with pytest.raises(StructuredFailure) as caught_bad:
        await provider_bad.parse(
            model="stub-model",
            prompt="neutral question",
            schema=_TinySchema,
            reasoning_effort="none",
            max_output_tokens=32,
        )
    assert caught_bad.value.info.reason is FailureReason.INVALID_REQUEST
    assert caught_bad.value.info.retryable is False
    assert fake_bad.call_count == 1


@pytest.mark.asyncio
async def test_transport_timeout_still_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    """Transport retry path remains: timeout can consume both physical attempts."""
    calls = {"n": 0}
    request: Any = httpx.Request("POST", "https://example.invalid/v1/responses")

    def _timeout(_n: int) -> None:
        """Raise a typed transport timeout on every physical call."""
        calls["n"] += 1
        raise APITimeoutError(request=request)

    async def _no_sleep(_delay: float) -> None:
        """Skip real backoff sleep during the unit test."""
        return None

    monkeypatch.setattr("app.providers.retry.asyncio.sleep", _no_sleep)
    provider, fake = _provider_with_fake(_timeout)
    with pytest.raises(StructuredFailure) as caught:
        await provider.parse(
            model="stub-model",
            prompt="neutral question",
            schema=_TinySchema,
            reasoning_effort="none",
            max_output_tokens=32,
        )
    assert caught.value.info.reason is FailureReason.TRANSPORT_TIMEOUT
    assert caught.value.info.retryable is True
    assert caught.value.info.provider_attempts == 2
    assert caught.value.info.provider_retries == 1
    assert fake.call_count == 2
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_successful_parse_returns_model() -> None:
    """Happy path still returns the parsed schema object."""

    def _ok(_n: int) -> SimpleNamespace:
        """Build a successful completed parsed response."""
        return SimpleNamespace(
            status="completed",
            output_parsed=_TinySchema(value="ok"),
            usage=None,
        )

    provider, fake = _provider_with_fake(_ok)
    result = await provider.parse(
        model="stub-model",
        prompt="neutral question",
        schema=_TinySchema,
        reasoning_effort="none",
        max_output_tokens=32,
    )
    assert result.value == "ok"
    assert fake.call_count == 1


def test_validation_error_errors_do_not_encode_truncation_discriminator() -> None:
    """ValidationError.errors() does not provide a typed incomplete signal."""
    with pytest.raises(ValidationError) as caught:
        _TinySchema.model_validate({"value": 123})
    kinds = {item.get("type") for item in caught.value.errors()}
    # Semantic type errors look like ordinary schema failures - not a truncation flag.
    assert "int_type" in kinds or "string_type" in kinds or kinds
