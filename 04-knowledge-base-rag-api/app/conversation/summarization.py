"""Trigger and generate typed conversation summaries with low reasoning effort."""

from __future__ import annotations

from importlib.resources import files
from uuid import UUID

from app.constants import (
    STRUCTURED_RETRY_TOKEN_CAP,
    SUMMARY_DEADLINE_RESERVE_SECONDS,
    SUMMARY_MAX_OUTPUT_TOKENS,
    SUMMARY_SCHEMA_VERSION,
    SUMMARY_TRIGGER_TOKENS,
    SUMMARY_TRIGGER_TURNS,
)
from app.conversation.schemas import ConversationSummaryContent, serialize_summary_for_prompt
from app.domain.models import Message
from app.failures import FailureReason, StructuredFailure
from app.indexing.errors import IndexValidationError
from app.ingestion.tokenization import Tokenizer
from app.providers.llm import LlmProvider
from app.texts.conversation import SUMMARY_PROVIDER_FAILED
from app.texts.prompt_assembly import (
    SECTION_PRIOR_SUMMARY,
    SECTION_UNSUMMARIZED_MESSAGES,
    SUMMARY_SCHEMA_VERSION_PREFIX,
    SUMMARY_TARGET_COVERED_PREFIX,
)

_PROMPT = (
    files("app.prompts").joinpath("summarize_conversation.txt").read_text(encoding="utf-8").strip()
)


def should_summarize(
    *,
    completed_turns: int,
    unsummarized_tokens: int,
    covered_through: int,
    trigger_turns: int = SUMMARY_TRIGGER_TURNS,
    trigger_tokens: int = SUMMARY_TRIGGER_TOKENS,
) -> bool:
    """Decide whether conversation memory requires summarization before the next ask.

    ``completed_turns`` must be on the same scale as ``covered_through`` (use the
    session's max completed sequence, not a divergent count, when callers have
    both). Unsummarized span is ``completed_turns - covered_through``.
    """
    unsummarized_turns = max(0, completed_turns - covered_through)
    if unsummarized_turns > trigger_turns:
        return True
    if unsummarized_tokens > trigger_tokens:
        return True
    return False


def summary_has_deadline_reserve(
    remaining_seconds: float | None,
    *,
    reserve: float = SUMMARY_DEADLINE_RESERVE_SECONDS,
) -> bool:
    """True when a summary LLM call may start given remaining wall-clock budget.

    ``None`` means no request clock is bound (CLI/tests) - always allow.
    """
    return remaining_seconds is None or remaining_seconds >= reserve


def estimate_unsummarized_tokens(
    messages: list[Message],
    tokenizer: Tokenizer,
) -> int:
    """Estimate tokens for the unsummarized transcript window."""
    if not messages:
        return 0
    joined = "\n".join(message.content for message in messages)
    return tokenizer.count(joined)


class ConversationSummarizer:
    """Produce one typed summary candidate without publishing it."""

    def __init__(
        self,
        provider: LlmProvider,
        *,
        model: str,
        max_output_tokens: int = SUMMARY_MAX_OUTPUT_TOKENS,
    ) -> None:
        """Retain the provider and summary output budget."""
        self._provider = provider
        self._model = model
        self._max_output_tokens = max_output_tokens

    async def summarize(
        self,
        *,
        user_messages: list[Message],
        covered_through_sequence: int,
        prior_summary: ConversationSummaryContent | None = None,
    ) -> ConversationSummaryContent:
        """Call the summary model once at effort low."""
        if not user_messages:
            raise IndexValidationError(SUMMARY_PROVIDER_FAILED)
        lines = [
            f"message_id={message.id} turn={message.turn_id}: {message.content}"
            for message in user_messages
        ]
        prompt = _PROMPT.format(reasoning_effort="low")
        if prior_summary is not None:
            prompt += SECTION_PRIOR_SUMMARY + serialize_summary_for_prompt(prior_summary)
        prompt += (
            SECTION_UNSUMMARIZED_MESSAGES
            + "\n".join(lines)
            + SUMMARY_TARGET_COVERED_PREFIX
            + str(covered_through_sequence)
            + SUMMARY_SCHEMA_VERSION_PREFIX
            + str(SUMMARY_SCHEMA_VERSION)
        )
        token_budget = self._max_output_tokens
        raw: ConversationSummaryContent | None = None
        try:
            raw = await self._provider.parse(
                model=self._model,
                prompt=prompt,
                schema=ConversationSummaryContent,
                reasoning_effort="low",
                max_output_tokens=token_budget,
            )
        except StructuredFailure as exc:
            # One bounded bump for truncated / schema-incomplete summary JSON.
            if (
                exc.info.reason
                in {
                    FailureReason.SCHEMA_FAILURE,
                    FailureReason.OUTPUT_INCOMPLETE,
                    FailureReason.PARSED_ABSENT,
                }
                and token_budget < 4000
            ):
                try:
                    raw = await self._provider.parse(
                        model=self._model,
                        prompt=prompt,
                        schema=ConversationSummaryContent,
                        reasoning_effort="low",
                        max_output_tokens=min(
                            4000,
                            max(token_budget * 2, STRUCTURED_RETRY_TOKEN_CAP),
                        ),
                    )
                except Exception as retry_exc:  # noqa: BLE001
                    raise IndexValidationError(SUMMARY_PROVIDER_FAILED) from retry_exc
            else:
                raise IndexValidationError(SUMMARY_PROVIDER_FAILED) from exc
        except IndexValidationError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise IndexValidationError(SUMMARY_PROVIDER_FAILED) from exc
        if raw is None:
            raise IndexValidationError(SUMMARY_PROVIDER_FAILED)
        return raw.model_copy(
            update={
                "schema_version": SUMMARY_SCHEMA_VERSION,
                "covered_through_sequence": covered_through_sequence,
            }
        )


def needs_rebuild(
    *,
    summary_version: int,
    rebuild_after_versions: int,
    contradiction: bool = False,
) -> bool:
    """Signal bounded rebuild after enough incrementals or a contradiction."""
    if contradiction:
        return True
    return summary_version >= rebuild_after_versions


def collect_message_ids(content: ConversationSummaryContent) -> frozenset[UUID]:
    """Collect every message id referenced by summary slots."""
    from app.conversation.schemas import all_provenanced_slots

    ids = {slot.message_id for slot in all_provenanced_slots(content)}
    ids.update(ref.message_id for ref in content.referents)
    return frozenset(ids)
