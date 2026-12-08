"""Score user-slot preservation on typed conversation summaries."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from app.conversation.schemas import (
    ConversationSummaryContent,
    ProvenancedSlot,
    all_provenanced_slots,
)
from app.conversation.validation import validate_summary_provenance
from app.domain.enums import MessageRole
from app.domain.models import Message


@dataclass(frozen=True, slots=True)
class SummaryEvalCase:
    """One fixture measuring whether active user slots survive summarization."""

    case_id: str
    user_texts: tuple[str, ...]
    expected_quotes: tuple[str, ...]
    expected_polarities: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SlotPreservationScore:
    """Numerator/denominator for user-slot preservation."""

    case_id: str
    preserved: int
    expected: int

    @property
    def ratio(self) -> float:
        """Return preserved / expected, or 1.0 when empty."""
        if self.expected == 0:
            return 1.0
        return self.preserved / self.expected


@dataclass(frozen=True, slots=True)
class SlotPreservationReport:
    """Aggregate the slot-preservation gate."""

    scores: tuple[SlotPreservationScore, ...]
    preserved: int
    expected: int

    @property
    def ratio(self) -> float:
        """Overall preservation rate."""
        if self.expected == 0:
            return 1.0
        return self.preserved / self.expected


def load_summary_cases(path: Path) -> tuple[SummaryEvalCase, ...]:
    """Load JSONL summary evaluation fixtures."""
    cases: list[SummaryEvalCase] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        raw = json.loads(line)
        cases.append(
            SummaryEvalCase(
                case_id=str(raw["case_id"]),
                user_texts=tuple(raw["user_texts"]),
                expected_quotes=tuple(raw["expected_quotes"]),
                expected_polarities=tuple(raw.get("expected_polarities", ())),
            )
        )
    return tuple(cases)


def _messages_for_case(case: SummaryEvalCase) -> list[Message]:
    """Build ephemeral Message records with stable ids for offline scoring."""
    from datetime import UTC, datetime
    from uuid import uuid4

    now = datetime.now(UTC)
    session_id = uuid4()
    messages: list[Message] = []
    for text in case.user_texts:
        messages.append(
            Message(
                id=uuid4(),
                session_id=session_id,
                turn_id=uuid4(),
                role=MessageRole.USER,
                content=text,
                created_at=now,
            )
        )
    return messages


def score_case(
    case: SummaryEvalCase,
    content: ConversationSummaryContent,
    *,
    user_messages: list[Message],
) -> SlotPreservationScore:
    """Count how many expected quotes appear as exact slot quotes."""
    slots: tuple[ProvenancedSlot, ...] = all_provenanced_slots(content)
    quotes = {slot.quote for slot in slots}
    texts = " ".join(slot.text for slot in slots)
    preserved = 0
    for quote in case.expected_quotes:
        if quote in quotes or any(quote in slot_quote for slot_quote in quotes) or quote in texts:
            preserved += 1
    if case.expected_polarities:
        polarities = {slot.polarity.value for slot in slots}
        for expected in case.expected_polarities:
            if expected not in polarities:
                preserved = max(0, preserved - 1)
    provenance = validate_summary_provenance(
        content,
        user_messages=user_messages,
        previous_covered=0,
        max_completed_sequence=max(1, len(user_messages)),
    )
    if not provenance.ok:
        preserved = 0
    return SlotPreservationScore(
        case_id=case.case_id,
        preserved=preserved,
        expected=max(1, len(case.expected_quotes)),
    )


async def run_summary_eval(
    cases: tuple[SummaryEvalCase, ...],
    *,
    provider: object | None = None,
    model: str | None = None,
) -> SlotPreservationReport:
    """Summarize fixtures and score slot preservation (OpenAI by default)."""
    from app.config import get_settings
    from app.conversation.summarization import ConversationSummarizer
    from app.providers.llm import LlmProvider
    from app.providers.openai_llm import OpenAILlmProvider

    scores: list[SlotPreservationScore] = []
    owns_provider = provider is None
    llm: LlmProvider
    if provider is None:
        settings = get_settings()
        llm = OpenAILlmProvider(
            api_key=settings.openai_api_key.get_secret_value(),
            timeout_seconds=settings.openai_timeout_seconds,
        )
        model_name = model or settings.active_openai_model
    else:
        llm = provider  # type: ignore[assignment]
        model_name = model or "stub"
    try:
        summarizer = ConversationSummarizer(llm, model=model_name)
        for case in cases:
            messages = _messages_for_case(case)
            content = await summarizer.summarize(
                user_messages=messages,
                covered_through_sequence=len(messages),
            )
            scores.append(score_case(case, content, user_messages=messages))
    finally:
        if owns_provider:
            await llm.close()
    preserved = sum(score.preserved for score in scores)
    expected = sum(score.expected for score in scores)
    return SlotPreservationReport(
        scores=tuple(scores),
        preserved=preserved,
        expected=expected,
    )
