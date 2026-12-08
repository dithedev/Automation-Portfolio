"""Verify required OpenAI API behavior with explicitly supplied credentials."""

import math
from typing import Literal

import pytest
from openai import AsyncOpenAI
from pydantic import BaseModel, ConfigDict

from app.config import get_settings
from app.texts.prompt_catalog import (
    COMPATIBILITY_EMBEDDING_INPUT,
    format_compatibility_prompt,
)

pytestmark = [
    pytest.mark.compatibility,
    pytest.mark.real_openai,
]

ReasoningEffort = Literal["none", "low", "medium"]

SUPPORTED_REASONING_EFFORTS: tuple[ReasoningEffort, ...] = (
    "none",
    "low",
    "medium",
)


class CompatibilityResult(BaseModel):
    """Represent the minimal typed result returned by the structured-output probe."""

    model_config = ConfigDict(extra="forbid")

    effort: ReasoningEffort
    value: Literal["ok"]


def _require_openai_api_key() -> str:
    """Return the configured API key or skip tests that require paid provider access."""
    api_key = get_settings().openai_api_key

    if api_key is None or not api_key.get_secret_value().strip():
        pytest.skip("Set OPENAI_API_KEY to run real OpenAI compatibility tests.")

    return api_key.get_secret_value()


def _create_openai_client() -> AsyncOpenAI:
    """Create a bounded client with SDK retries disabled for deterministic probing."""
    settings = get_settings()

    return AsyncOpenAI(
        api_key=_require_openai_api_key(),
        timeout=float(settings.openai_timeout_seconds),
        max_retries=0,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("reasoning_effort", SUPPORTED_REASONING_EFFORTS)
async def test_responses_api_supports_structured_output_and_usage(
    reasoning_effort: ReasoningEffort,
) -> None:
    """Verify each production effort returns typed output and complete usage counters."""
    settings = get_settings()

    async with _create_openai_client() as client:
        response = await client.responses.parse(
            model=settings.openai_model,
            input=format_compatibility_prompt(reasoning_effort),
            reasoning={"effort": reasoning_effort},
            text_format=CompatibilityResult,
            max_output_tokens=2000,
        )

    assert response.status == "completed"
    assert response.output_parsed == CompatibilityResult(
        effort=reasoning_effort,
        value="ok",
    )
    assert response.reasoning is not None
    assert response.reasoning.effort == reasoning_effort

    usage = response.usage

    assert usage is not None
    assert usage.input_tokens > 0
    assert usage.output_tokens > 0
    assert usage.total_tokens == usage.input_tokens + usage.output_tokens
    assert usage.input_tokens_details.cached_tokens >= 0
    assert usage.output_tokens_details.reasoning_tokens >= 0


@pytest.mark.asyncio
async def test_embedding_api_returns_configured_vector_dimensions() -> None:
    """Verify the selected embedding model returns a finite non-empty 1536-value vector."""
    settings = get_settings()

    async with _create_openai_client() as client:
        response = await client.embeddings.create(
            model=settings.embedding_model,
            input=[COMPATIBILITY_EMBEDDING_INPUT],
            dimensions=settings.embedding_dimensions,
            encoding_format="float",
        )

    assert len(response.data) == 1
    assert response.data[0].index == 0

    vector = response.data[0].embedding

    assert len(vector) == settings.embedding_dimensions
    assert all(math.isfinite(value) for value in vector)
    assert any(value != 0.0 for value in vector)
    assert response.usage.prompt_tokens > 0
    assert response.usage.total_tokens == response.usage.prompt_tokens
