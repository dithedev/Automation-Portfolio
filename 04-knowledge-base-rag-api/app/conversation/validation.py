"""Validate typed summary provenance before publication."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

from app.conversation.schemas import (
    ConversationSummaryContent,
    ProvenancedSlot,
    SlotPolarity,
    all_provenanced_slots,
)
from app.domain.models import Message
from app.texts.conversation import (
    SUMMARY_COVERAGE_INVALID,
    SUMMARY_FOREIGN_MESSAGE,
    SUMMARY_HYPOTHESIS_UPGRADE,
    SUMMARY_PROVENANCE_INVALID,
    SUMMARY_QUOTE_MISMATCH,
)


@dataclass(frozen=True, slots=True)
class ProvenanceIssue:
    """Retain one deterministic summary validation failure."""

    code: str


@dataclass(frozen=True, slots=True)
class ProvenanceResult:
    """Expose whether a summary may be published."""

    ok: bool
    issues: tuple[ProvenanceIssue, ...]


def _slots(content: ConversationSummaryContent) -> tuple[ProvenancedSlot, ...]:
    """Collect every provenanced user slot including discussed topics."""
    return all_provenanced_slots(content)


def _rebind_slot_to_user_message(
    slot: ProvenancedSlot,
    by_id: Mapping[UUID, Message],
    user_messages: Sequence[Message],
) -> ProvenancedSlot | None:
    """Keep a slot only when quote provenance binds to exactly one USER message.

    Hallucinated message_ids are repaired when the quote uniquely matches one
    allowlisted USER message. Ambiguous or unmatched quotes are dropped.
    """
    message = by_id.get(slot.message_id)
    if message is not None and slot.quote in message.content:
        return slot
    matches = [item for item in user_messages if slot.quote and slot.quote in item.content]
    if len(matches) != 1:
        return None
    return slot.model_copy(update={"message_id": matches[0].id})


def sanitize_summary_against_user_messages(
    content: ConversationSummaryContent,
    user_messages: Sequence[Message],
) -> ConversationSummaryContent:
    """Drop or rebind slots that cannot be provenanced to allowlisted USER messages.

    Prefer publishing a thinner validated summary when at least one provenanced
    slot or referent survives (foreign ids with exact unique quotes may rebind).
    If the model emitted provenanced content and every slot/referent is dropped,
    return the original unsanitized candidate so validate fails closed instead of
    advancing coverage with a hollow summary.
    """
    by_id = {message.id: message for message in user_messages}

    def _clean(slots: tuple[ProvenancedSlot, ...]) -> tuple[ProvenancedSlot, ...]:
        """Keep unique slots that rebind to allowlisted USER messages."""
        kept: list[ProvenancedSlot] = []
        seen: set[tuple[UUID, str]] = set()
        for slot in slots:
            rebound = _rebind_slot_to_user_message(slot, by_id, user_messages)
            if rebound is None:
                continue
            key = (rebound.message_id, rebound.quote)
            if key in seen:
                continue
            seen.add(key)
            kept.append(rebound)
        return tuple(kept)

    referents = []
    for ref in content.referents:
        message = by_id.get(ref.message_id)
        if message is not None and ref.quote in message.content:
            referents.append(ref)
            continue
        matches = [item for item in user_messages if ref.quote and ref.quote in item.content]
        if len(matches) == 1:
            referents.append(ref.model_copy(update={"message_id": matches[0].id}))

    cleaned = content.model_copy(
        update={
            "user_entities": _clean(content.user_entities),
            "user_conditions": _clean(content.user_conditions),
            "discussed_topics": _clean(content.discussed_topics),
            "referents": tuple(referents),
        }
    )
    had_emitted = bool(_slots(content) or content.referents)
    kept = bool(_slots(cleaned) or cleaned.referents)
    if had_emitted and not kept:
        return content
    return cleaned


def retain_prior_assertion_slots(
    candidate: ConversationSummaryContent,
    previous: ConversationSummaryContent | None,
    *,
    user_messages: Sequence[Message],
) -> ConversationSummaryContent:
    """Union prior assertion/correction slots the model omitted.

    Retention is deterministic: validated prior USER slots with live message
    provenance are copied into the candidate when missing. A newer CORRECTION
    on the same scope_key in the candidate still wins. This avoids rejecting
    every incremental summary when the model paraphrases and drops retained
    slots, which otherwise retriggers summary on every subsequent turn.
    """
    if previous is None:
        return candidate
    by_id = {message.id: message for message in user_messages}
    current_by_scope = {slot.scope_key: slot for slot in _slots(candidate) if slot.scope_key}
    current_keys = {(slot.scope_key or slot.quote, slot.message_id) for slot in _slots(candidate)}

    add_entities: list[ProvenancedSlot] = []
    add_conditions: list[ProvenancedSlot] = []
    add_topics: list[ProvenancedSlot] = []

    def _consider(slot: ProvenancedSlot, bucket: list[ProvenancedSlot]) -> None:
        """Queue a prior slot when it still applies and is not superseded."""
        if slot.polarity not in {SlotPolarity.ASSERTION, SlotPolarity.CORRECTION}:
            return
        if slot.message_id not in by_id:
            return
        message = by_id[slot.message_id]
        if slot.quote not in message.content:
            return
        if slot.scope_key:
            replacement = current_by_scope.get(slot.scope_key)
            if replacement is not None and replacement.polarity is SlotPolarity.CORRECTION:
                return
            if replacement is not None:
                return
        key = (slot.scope_key or slot.quote, slot.message_id)
        if key in current_keys:
            return
        bucket.append(slot)
        current_keys.add(key)

    for slot in previous.user_entities:
        _consider(slot, add_entities)
    for slot in previous.user_conditions:
        _consider(slot, add_conditions)
    for slot in previous.discussed_topics:
        _consider(slot, add_topics)

    if not (add_entities or add_conditions or add_topics):
        return candidate
    return candidate.model_copy(
        update={
            "user_entities": candidate.user_entities + tuple(add_entities),
            "user_conditions": candidate.user_conditions + tuple(add_conditions),
            "discussed_topics": candidate.discussed_topics + tuple(add_topics),
        }
    )


def validate_summary_provenance(
    content: ConversationSummaryContent,
    *,
    user_messages: Sequence[Message],
    previous_covered: int,
    max_completed_sequence: int,
    previous_content: ConversationSummaryContent | None = None,
    allow_rebuild: bool = False,
) -> ProvenanceResult:
    """Run summary provenance checks against original user messages."""
    by_id: dict[UUID, Message] = {message.id: message for message in user_messages}
    issues: list[str] = []

    if allow_rebuild:
        if content.covered_through_sequence < 1:
            issues.append(SUMMARY_COVERAGE_INVALID)
    elif content.covered_through_sequence <= previous_covered:
        issues.append(SUMMARY_COVERAGE_INVALID)
    if content.covered_through_sequence > max_completed_sequence:
        issues.append(SUMMARY_COVERAGE_INVALID)

    for slot in _slots(content):
        message = by_id.get(slot.message_id)
        if message is None:
            issues.append(SUMMARY_FOREIGN_MESSAGE)
            continue
        if slot.quote not in message.content:
            issues.append(SUMMARY_QUOTE_MISMATCH)

    for ref in content.referents:
        message = by_id.get(ref.message_id)
        if message is None:
            issues.append(SUMMARY_FOREIGN_MESSAGE)
            continue
        if ref.quote not in message.content:
            issues.append(SUMMARY_QUOTE_MISMATCH)

    if previous_content is not None:
        issues.extend(_check_polarity_monotonicity(previous_content, content))
        issues.extend(_check_negation_retained(previous_content, content, by_id))
        issues.extend(_check_assertion_slots_retained(previous_content, content, by_id))

    if (
        not _slots(content)
        and not content.referents
        and not content.active_topic
        and not content.discussed_topics
    ):
        # Empty summaries are allowed only when covering turns with no extractable slots.
        pass

    unique = tuple(dict.fromkeys(issues))
    return ProvenanceResult(
        ok=not unique,
        issues=tuple(ProvenanceIssue(code=code) for code in unique),
    )


def _check_polarity_monotonicity(
    previous: ConversationSummaryContent,
    current: ConversationSummaryContent,
) -> list[str]:
    """Reject hypothesis slots that were upgraded to assertions."""
    issues: list[str] = []
    prior = {
        (slot.scope_key or slot.quote, slot.message_id): slot.polarity for slot in _slots(previous)
    }
    for slot in _slots(current):
        key = (slot.scope_key or slot.quote, slot.message_id)
        old = prior.get(key)
        if old is SlotPolarity.HYPOTHESIS and slot.polarity is SlotPolarity.ASSERTION:
            issues.append(SUMMARY_HYPOTHESIS_UPGRADE)
    return issues


def _check_negation_retained(
    previous: ConversationSummaryContent,
    current: ConversationSummaryContent,
    by_id: Mapping[UUID, Message],
) -> list[str]:
    """Require prior negation slots to remain when their messages are still covered."""
    issues: list[str] = []
    current_keys = {(slot.scope_key or slot.quote, slot.message_id) for slot in _slots(current)}
    for slot in _slots(previous):
        if slot.polarity is not SlotPolarity.NEGATION:
            continue
        if slot.message_id not in by_id:
            continue
        key = (slot.scope_key or slot.quote, slot.message_id)
        if key not in current_keys:
            issues.append(SUMMARY_PROVENANCE_INVALID)
    return issues


def _check_assertion_slots_retained(
    previous: ConversationSummaryContent,
    current: ConversationSummaryContent,
    by_id: Mapping[UUID, Message],
) -> list[str]:
    """Retain prior assertion/correction slots (nicknames, tickets, aliases) still covered.

    A newer CORRECTION on the same scope_key may replace a prior assertion.
    """
    issues: list[str] = []
    current_by_scope = {slot.scope_key: slot for slot in _slots(current) if slot.scope_key}
    current_keys = {(slot.scope_key or slot.quote, slot.message_id) for slot in _slots(current)}
    for slot in _slots(previous):
        if slot.polarity not in {SlotPolarity.ASSERTION, SlotPolarity.CORRECTION}:
            continue
        if slot.message_id not in by_id:
            continue
        if slot.scope_key:
            replacement = current_by_scope.get(slot.scope_key)
            if replacement is not None and replacement.polarity is SlotPolarity.CORRECTION:
                continue
        key = (slot.scope_key or slot.quote, slot.message_id)
        if key not in current_keys:
            issues.append(SUMMARY_PROVENANCE_INVALID)
    return issues
