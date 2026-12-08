"""Generate structured outputs through the OpenAI Responses API."""

from typing import TypeVar

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    AuthenticationError,
    BadRequestError,
    OpenAIError,
    RateLimitError,
)
from pydantic import BaseModel, ValidationError

from app.constants import EVENT_PROVIDER_RETRY
from app.evaluation.usage import TokenUsage
from app.failures import (
    STRUCTURED_TRANSIENT_RETRY_REASONS,
    FailureReason,
    FailureStage,
    StructuredFailure,
    structured_failure,
)
from app.observability.logging import emit_event
from app.providers.deadline import get_deadline_clock
from app.providers.llm import Effort, ParseCallMetadata, ParseMetadataSink, ServiceTier
from app.providers.retry import DeadlineExceededError, run_with_retries

ModelT = TypeVar("ModelT", bound=BaseModel)


def _usage_from_response(response: object) -> TokenUsage:
    """Extract token counts without retaining chain-of-thought text."""
    usage = getattr(response, "usage", None)
    if usage is None:
        return TokenUsage()
    input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
    output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
    details = getattr(usage, "output_tokens_details", None)
    reasoning = int(getattr(details, "reasoning_tokens", 0) or 0) if details else 0
    cached_details = getattr(usage, "input_tokens_details", None)
    cached = int(getattr(cached_details, "cached_tokens", 0) or 0) if cached_details else 0
    return TokenUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        reasoning_tokens=reasoning,
        cached_tokens=cached,
    )


def _attempts_or_none(attempt_count: list[int]) -> int | None:
    """Return the recorded physical attempt count when present."""
    if not attempt_count:
        return None
    return attempt_count[0]


def _incomplete_reason(response: object) -> str | None:
    """Read typed incomplete_details.reason via attribute access only."""
    details = getattr(response, "incomplete_details", None)
    if details is None:
        return None
    reason = getattr(details, "reason", None)
    if reason is None:
        return None
    return str(reason)


def _failure_for_response_status(
    response: object,
    *,
    provider_attempts: int | None,
) -> StructuredFailure:
    """Map response.status / incomplete_details.reason to a non-heuristic failure.

    No current IncompleteDetails.reason is a typed transient transport/flaky
    signal. Retryable only when the reason is in STRUCTURED_TRANSIENT_RETRY_REASONS
    (empty today).
    """
    status = getattr(response, "status", None)
    if status == "incomplete":
        incomplete_reason = _incomplete_reason(response)
        retryable = (
            incomplete_reason is not None
            and incomplete_reason in STRUCTURED_TRANSIENT_RETRY_REASONS
        )
        return structured_failure(
            stage=FailureStage.PROVIDER,
            reason=FailureReason.OUTPUT_INCOMPLETE,
            retryable=retryable,
            provider_attempts=provider_attempts,
            incomplete_reason=incomplete_reason,
        )
    if status == "completed":
        return structured_failure(
            stage=FailureStage.PROVIDER,
            reason=FailureReason.PARSED_ABSENT,
            retryable=False,
            provider_attempts=provider_attempts,
        )
    # failed / cancelled / refused / queued / in_progress / unknown
    return structured_failure(
        stage=FailureStage.PROVIDER,
        reason=FailureReason.PROVIDER_FAILED,
        retryable=False,
        provider_attempts=provider_attempts,
    )


def _failure_from_openai_error(
    error: OpenAIError,
    *,
    provider_attempts: int | None,
) -> Exception:
    """Map typed OpenAI errors to StructuredFailure without substring truncation heuristics."""
    if isinstance(error, APITimeoutError):
        return structured_failure(
            stage=FailureStage.PROVIDER,
            reason=FailureReason.TRANSPORT_TIMEOUT,
            retryable=True,
            provider_attempts=provider_attempts,
        )
    if isinstance(error, APIConnectionError):
        return structured_failure(
            stage=FailureStage.PROVIDER,
            reason=FailureReason.CONNECTION_FAILURE,
            retryable=True,
            provider_attempts=provider_attempts,
        )
    if isinstance(error, RateLimitError):
        return structured_failure(
            stage=FailureStage.PROVIDER,
            reason=FailureReason.RATE_LIMIT,
            retryable=True,
            provider_attempts=provider_attempts,
        )
    if isinstance(error, AuthenticationError):
        return structured_failure(
            stage=FailureStage.PROVIDER,
            reason=FailureReason.AUTHENTICATION,
            retryable=False,
            provider_attempts=provider_attempts,
        )
    if isinstance(error, BadRequestError):
        return structured_failure(
            stage=FailureStage.PROVIDER,
            reason=FailureReason.INVALID_REQUEST,
            retryable=False,
            provider_attempts=provider_attempts,
        )
    if isinstance(error, APIStatusError):
        code = error.status_code
        if code in {408, 429, 500, 502, 503, 504}:
            reason = FailureReason.RATE_LIMIT if code == 429 else FailureReason.PROVIDER_5XX
            if code == 408:
                reason = FailureReason.TRANSPORT_TIMEOUT
            return structured_failure(
                stage=FailureStage.PROVIDER,
                reason=reason,
                retryable=True,
                provider_attempts=provider_attempts,
            )
        return structured_failure(
            stage=FailureStage.PROVIDER,
            reason=FailureReason.PROVIDER_FAILED,
            retryable=False,
            provider_attempts=provider_attempts,
        )
    return structured_failure(
        stage=FailureStage.PROVIDER,
        reason=FailureReason.PROVIDER_FAILED,
        retryable=False,
        provider_attempts=provider_attempts,
    )


class OpenAILlmProvider:
    """Own one bounded OpenAI client for structured reasoning calls."""

    def __init__(
        self,
        *,
        api_key: str,
        timeout_seconds: int,
    ) -> None:
        """Create a client with SDK retries disabled."""
        self._client = AsyncOpenAI(
            api_key=api_key,
            timeout=float(timeout_seconds),
            max_retries=0,
        )
        self.last_usage: TokenUsage | None = None
        self.usage_events: list[TokenUsage] = []

    async def parse(
        self,
        *,
        model: str,
        prompt: str,
        schema: type[ModelT],
        reasoning_effort: Effort,
        max_output_tokens: int,
        service_tier: ServiceTier | None = None,
        on_metadata: ParseMetadataSink | None = None,
    ) -> ModelT:
        """Request one typed object or raise a StructuredFailure with stage=provider."""
        clock = get_deadline_clock()
        attempt_count: list[int] = []

        async def _once() -> ModelT:
            """Perform one responses.parse call for the retry wrapper."""
            if attempt_count and attempt_count[0] > 1:
                emit_event(EVENT_PROVIDER_RETRY, attempt=attempt_count[0], stage="llm")
            if service_tier is not None:
                response = await self._client.responses.parse(
                    model=model,
                    input=prompt,
                    reasoning={"effort": reasoning_effort},
                    text_format=schema,
                    max_output_tokens=max_output_tokens,
                    service_tier=service_tier,
                )
            else:
                response = await self._client.responses.parse(
                    model=model,
                    input=prompt,
                    reasoning={"effort": reasoning_effort},
                    text_format=schema,
                    max_output_tokens=max_output_tokens,
                )
            usage = _usage_from_response(response)
            self.last_usage = usage
            self.usage_events.append(usage)
            status = getattr(response, "status", None)
            parsed = getattr(response, "output_parsed", None)
            attempts = _attempts_or_none(attempt_count)
            if status != "completed":
                raise _failure_for_response_status(
                    response,
                    provider_attempts=attempts,
                )
            if parsed is None:
                # Presence of incomplete_details alone does not make this retryable.
                raise structured_failure(
                    stage=FailureStage.PROVIDER,
                    reason=FailureReason.PARSED_ABSENT,
                    retryable=False,
                    provider_attempts=attempts,
                )
            if on_metadata is not None:
                # Fail-safe: observability sink must never break a successful parse.
                # Catch only the callback - do not log exception/payload/prompt/secrets.
                try:
                    served = getattr(response, "service_tier", None)
                    on_metadata(
                        ParseCallMetadata(
                            requested_service_tier=service_tier,
                            served_service_tier=(str(served) if served is not None else None),
                            provider_attempts=attempts,
                            usage=usage,
                            llm_stage=None,
                        )
                    )
                except Exception:
                    pass
            return parsed  # type: ignore[no-any-return]

        try:
            return await run_with_retries(
                _once,
                clock=clock,
                attempt_count=attempt_count,
            )
        except StructuredFailure:
            # Re-raise typed failures from _once unchanged (already classified).
            raise
        except ValidationError:
            # No reliable typed incomplete discriminator from ValidationError.errors()
            # alone - classify as non-retryable schema failure.
            raise structured_failure(
                stage=FailureStage.PROVIDER,
                reason=FailureReason.SCHEMA_FAILURE,
                retryable=False,
                provider_attempts=_attempts_or_none(attempt_count),
            ) from None
        except DeadlineExceededError as error:
            raise structured_failure(
                stage=FailureStage.PROVIDER,
                reason=FailureReason.TRANSPORT_TIMEOUT,
                retryable=True,
                provider_attempts=_attempts_or_none(attempt_count),
            ) from error
        except OpenAIError as error:
            mapped = _failure_from_openai_error(
                error,
                provider_attempts=_attempts_or_none(attempt_count),
            )
            raise mapped from error

    async def close(self) -> None:
        """Close the underlying asynchronous HTTP client."""
        await self._client.close()
