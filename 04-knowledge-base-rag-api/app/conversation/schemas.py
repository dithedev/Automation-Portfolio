"""Define the typed conversation-summary contract for long-context memory."""

from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.constants import SUMMARY_DISCUSSED_TOPICS_MAX, SUMMARY_SCHEMA_VERSION


class SlotPolarity(StrEnum):
    """Describe how a user-stated slot should be interpreted."""

    ASSERTION = "assertion"
    HYPOTHESIS = "hypothesis"
    NEGATION = "negation"
    CORRECTION = "correction"


class SummaryRecord(BaseModel):
    """Reject unknown summary fields and prevent mutation."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class ProvenancedSlot(SummaryRecord):
    """Bind one user-stated fact to an exact original message span."""

    message_id: UUID
    quote: str = Field(min_length=1, max_length=400)
    polarity: SlotPolarity = SlotPolarity.ASSERTION
    scope_key: str | None = None
    text: str = Field(min_length=1, max_length=500)


class ReferentSlot(SummaryRecord):
    """Retain an unresolved referent for later clarification."""

    message_id: UUID
    quote: str = Field(min_length=1, max_length=400)
    description: str = Field(min_length=1, max_length=500)


class ConversationSummaryContent(SummaryRecord):
    """Expose validated summary slots without trusting assistant product facts."""

    schema_version: str = SUMMARY_SCHEMA_VERSION
    covered_through_sequence: int = Field(ge=1)
    active_topic: str | None = None
    user_entities: tuple[ProvenancedSlot, ...] = ()
    user_conditions: tuple[ProvenancedSlot, ...] = ()
    discussed_topics: tuple[ProvenancedSlot, ...] = ()
    unresolved_questions: tuple[str, ...] = ()
    pending_clarification: str | None = None
    referents: tuple[ReferentSlot, ...] = ()
    ambiguities: tuple[str, ...] = ()

    @field_validator("discussed_topics")
    @classmethod
    def cap_discussed_topics(
        cls, value: tuple[ProvenancedSlot, ...]
    ) -> tuple[ProvenancedSlot, ...]:
        """Bound topic retention without OpenAI maxItems schema friction."""
        if len(value) <= SUMMARY_DISCUSSED_TOPICS_MAX:
            return value
        return value[:SUMMARY_DISCUSSED_TOPICS_MAX]


def all_provenanced_slots(content: ConversationSummaryContent) -> tuple[ProvenancedSlot, ...]:
    """Return entities, conditions, and discussed topics for retention and reanchor."""
    return content.user_entities + content.user_conditions + content.discussed_topics


def serialize_summary_for_prompt(content: ConversationSummaryContent) -> str:
    """Render a compact, analysis-safe summary block without assistant facts."""
    lines = [
        f"schema_version={content.schema_version}",
        f"covered_through_sequence={content.covered_through_sequence}",
    ]
    if content.active_topic:
        lines.append(f"active_topic={content.active_topic}")
    for slot in content.user_entities:
        lines.append(
            f"entity[{slot.polarity.value}] scope={slot.scope_key or '-'} "
            f"msg={slot.message_id} quote={slot.quote!r} text={slot.text}"
        )
    for slot in content.user_conditions:
        lines.append(
            f"condition[{slot.polarity.value}] scope={slot.scope_key or '-'} "
            f"msg={slot.message_id} quote={slot.quote!r} text={slot.text}"
        )
    for slot in content.discussed_topics:
        lines.append(
            f"topic[{slot.polarity.value}] scope={slot.scope_key or '-'} "
            f"msg={slot.message_id} quote={slot.quote!r} text={slot.text}"
        )
    for item in content.unresolved_questions:
        lines.append(f"unresolved={item}")
    if content.pending_clarification:
        lines.append(f"pending_clarification={content.pending_clarification}")
    for ref in content.referents:
        lines.append(f"referent msg={ref.message_id} quote={ref.quote!r} {ref.description}")
    for item in content.ambiguities:
        lines.append(f"ambiguity={item}")
    return "Validated conversation summary:\n" + "\n".join(lines)
