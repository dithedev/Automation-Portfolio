"""Declare the structured LLM provider boundary used by query analysis."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Protocol, TypeVar

from pydantic import BaseModel

from app.evaluation.usage import TokenUsage

Effort = Literal["none", "low", "medium"]
ServiceTier = Literal["default", "fast"]
ModelT = TypeVar("ModelT", bound=BaseModel)


class LlmCallStage(StrEnum):
    """Identify which ask-pipeline LLM stage produced parse metadata."""

    analysis = "analysis"
    assessment = "assessment"
    direct_grounded = "direct_grounded"
    answer = "answer"
    verification = "verification"
    repair = "repair"


@dataclass(frozen=True, slots=True)
class ParseCallMetadata:
    """Safe request-local metadata from one structured provider parse call."""

    requested_service_tier: ServiceTier | None
    served_service_tier: str | None
    provider_attempts: int | None
    usage: TokenUsage | None
    llm_stage: LlmCallStage | None = None


ParseMetadataSink = Callable[[ParseCallMetadata], None]


class LlmProvider(Protocol):
    """Produce validated structured outputs with explicit reasoning effort."""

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
        """Return one typed object or raise a provider error."""
        ...

    async def close(self) -> None:
        """Release provider resources."""
        ...
