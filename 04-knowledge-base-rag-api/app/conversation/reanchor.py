"""Re-anchor provenanced summary slots to real USER messages for H-evidence."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from uuid import UUID

from app.conversation.schemas import (
    ConversationSummaryContent,
    ProvenancedSlot,
    SlotPolarity,
    all_provenanced_slots,
)
from app.domain.enums import MessageRole
from app.domain.models import Message


def _slots(content: ConversationSummaryContent) -> tuple[ProvenancedSlot, ...]:
    """Collect every provenanced user entity, condition, and discussed topic."""
    return all_provenanced_slots(content)


def active_slots_after_supersession(
    content: ConversationSummaryContent,
) -> tuple[ProvenancedSlot, ...]:
    """Return active USER slots; newer CORRECTION on the same scope_key wins."""
    by_scope: dict[str, ProvenancedSlot] = {}
    no_scope: list[ProvenancedSlot] = []
    for slot in _slots(content):
        if not slot.scope_key:
            no_scope.append(slot)
            continue
        prev = by_scope.get(slot.scope_key)
        if prev is None:
            by_scope[slot.scope_key] = slot
            continue
        if slot.polarity is SlotPolarity.CORRECTION:
            by_scope[slot.scope_key] = slot
            continue
        if prev.polarity is SlotPolarity.CORRECTION:
            continue
        by_scope[slot.scope_key] = slot
    return tuple(by_scope.values()) + tuple(no_scope)


def revalidate_slot_against_message(slot: ProvenancedSlot, message: Message) -> bool:
    """Require USER role and exact quote provenance against the live message."""
    role = message.role.value if hasattr(message.role, "value") else str(message.role)
    if role != MessageRole.USER.value:
        return False
    return slot.quote in message.content


def select_reanchored_messages(
    content: ConversationSummaryContent,
    messages_by_id: Mapping[UUID, Message],
) -> list[Message]:
    """Load backing USER messages for active slots that still re-validate."""
    selected: list[Message] = []
    seen: set[UUID] = set()
    for slot in active_slots_after_supersession(content):
        message = messages_by_id.get(slot.message_id)
        if message is None:
            continue
        if not revalidate_slot_against_message(slot, message):
            continue
        if message.id in seen:
            continue
        seen.add(message.id)
        selected.append(message)
    return selected


def superseded_message_ids(content: ConversationSummaryContent) -> frozenset[UUID]:
    """Return slot message ids replaced by a newer CORRECTION on the same scope."""
    active = {slot.message_id for slot in active_slots_after_supersession(content)}
    all_ids = {slot.message_id for slot in _slots(content)}
    return frozenset(all_ids - active)


def select_post_cover_user_pins(
    messages: Sequence[Message],
    *,
    retained_ids: set[UUID] | frozenset[UUID],
    summary: ConversationSummaryContent | None = None,
) -> list[Message]:
    """Select USER messages outside the retained recent window for pin retention.

    ASSISTANT messages are never pinned. Summary supersession excludes message
    ids replaced by a CORRECTION on the same scope_key. Callers pass the
    window-dropped prefix (or full post-cover transcript); ids already in the
    recent window or already pinned should be listed in ``retained_ids``.
    """
    blocked: set[UUID] = set(retained_ids)
    if summary is not None:
        blocked |= set(superseded_message_ids(summary))
    selected: list[Message] = []
    seen: set[UUID] = set()
    for message in messages:
        if message.id in blocked or message.id in seen:
            continue
        role = message.role.value if hasattr(message.role, "value") else str(message.role)
        if role != MessageRole.USER.value:
            continue
        seen.add(message.id)
        selected.append(message)
    return selected


def select_retained_user_pins(
    *,
    summary: ConversationSummaryContent | None,
    messages_by_id: Mapping[UUID, Message],
    post_cover_messages: Sequence[Message] = (),
    window_dropped: Sequence[Message] = (),
    already_retained_ids: set[UUID] | frozenset[UUID] = frozenset(),
) -> list[Message]:
    """Unify slot reanchor and post-cover USER promotion into one pin list.

    Covered long-term recall uses provenanced summary slots (entities, conditions,
    discussed topics). Soft-window overflow uses post-cover USER promotion with
    supersession blocking. ASSISTANT messages are never pinned.
    """
    pinned: list[Message] = []
    if summary is not None:
        pinned.extend(select_reanchored_messages(summary, messages_by_id))
    retained = set(already_retained_ids) | {message.id for message in pinned}
    # Prefer explicit window_dropped; otherwise treat post_cover as the promote pool
    # only when the caller already clamped (empty window_dropped means promote from
    # messages not in already_retained).
    promote_pool = window_dropped if window_dropped else ()
    if promote_pool:
        pinned.extend(
            select_post_cover_user_pins(
                promote_pool,
                retained_ids=retained,
                summary=summary,
            )
        )
    return pinned
