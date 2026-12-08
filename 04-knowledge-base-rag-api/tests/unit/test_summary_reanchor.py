"""Re-anchor provenanced summary slots to USER messages for H-allowlist."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from app.conversation.memory import pack_recent_memory, user_history_allowlist
from app.conversation.reanchor import (
    active_slots_after_supersession,
    select_post_cover_user_pins,
    select_reanchored_messages,
    superseded_message_ids,
)
from app.conversation.schemas import ConversationSummaryContent, ProvenancedSlot, SlotPolarity
from app.domain.enums import MessageRole
from app.domain.models import Message
from app.ingestion.tokenization import TiktokenTokenizer


def _msg(
    content: str,
    *,
    role: MessageRole = MessageRole.USER,
    mid: object | None = None,
) -> Message:
    """Build one transcript message for re-anchor fixtures."""
    from uuid import UUID

    message_id = mid if isinstance(mid, UUID) else uuid4()
    return Message(
        id=message_id,
        session_id=uuid4(),
        turn_id=uuid4(),
        role=role,
        content=content,
        created_at=datetime.now(UTC),
    )


def test_correction_supersedes_assertion_same_scope() -> None:
    """Newer CORRECTION on the same scope_key replaces the prior assertion."""
    mid = uuid4()
    content = ConversationSummaryContent(
        covered_through_sequence=2,
        user_entities=(
            ProvenancedSlot(
                message_id=mid,
                quote="6 members",
                text="members=6",
                polarity=SlotPolarity.ASSERTION,
                scope_key="members",
            ),
            ProvenancedSlot(
                message_id=uuid4(),
                quote="8 accepted members",
                text="members=8",
                polarity=SlotPolarity.CORRECTION,
                scope_key="members",
            ),
        ),
    )
    active = active_slots_after_supersession(content)
    assert len(active) == 1
    assert active[0].text == "members=8"
    assert active[0].polarity is SlotPolarity.CORRECTION


def test_orbit_reanchor_appears_in_user_allowlist_after_summary() -> None:
    """Covered ORBIT USER message remains citable via re-anchored H labels."""
    orbit_id = uuid4()
    orbit = _msg("Our CRM nickname is ORBIT.", mid=orbit_id)
    recent = [_msg("What is Team monthly?")]
    summary = ConversationSummaryContent(
        covered_through_sequence=1,
        user_entities=(
            ProvenancedSlot(
                message_id=orbit_id,
                quote="ORBIT",
                text="CRM nickname ORBIT",
                scope_key="crm_nickname",
            ),
        ),
    )
    selected = select_reanchored_messages(summary, {orbit_id: orbit})
    assert selected == [orbit]
    packed = pack_recent_memory(
        recent,
        tokenizer=TiktokenTokenizer(),
        token_budget=3500,
        current_question="Remind me our CRM nickname.",
        summary=summary,
        pinned=selected,
    )
    allow = user_history_allowlist(packed.history_labels)
    excerpts = {label.excerpt for label in packed.history_labels if label.label in allow}
    assert any("ORBIT" in excerpt for excerpt in excerpts)


def test_zebra_reanchor_and_reject_bad_quote() -> None:
    """ZEBRA-9 re-anchors; slots with quote mismatch are dropped."""
    zebra_id = uuid4()
    zebra = _msg("Support ticket prefix is ZEBRA-9.", mid=zebra_id)
    summary = ConversationSummaryContent(
        covered_through_sequence=1,
        user_conditions=(
            ProvenancedSlot(
                message_id=zebra_id,
                quote="ZEBRA-9",
                text="ticket ZEBRA-9",
                scope_key="ticket",
            ),
            ProvenancedSlot(
                message_id=uuid4(),
                quote="not-in-message",
                text="bogus",
                scope_key="bogus",
            ),
        ),
    )
    selected = select_reanchored_messages(summary, {zebra_id: zebra})
    assert len(selected) == 1
    assert "ZEBRA-9" in selected[0].content


def test_assistant_message_never_reanchored() -> None:
    """ASSISTANT rows must never enter the re-anchored USER allowlist."""
    mid = uuid4()
    assistant = _msg("Team monthly is USD 18.", role=MessageRole.ASSISTANT, mid=mid)
    summary = ConversationSummaryContent(
        covered_through_sequence=1,
        user_entities=(ProvenancedSlot(message_id=mid, quote="USD 18", text="price 18"),),
    )
    assert select_reanchored_messages(summary, {mid: assistant}) == []


def test_pinned_survives_long_recent_window() -> None:
    """Reanchored USER pins remain after a long recent-history clamp."""
    fact_id = uuid4()
    fact = _msg("CatalogItem period uses no annual multiplier.", mid=fact_id)
    recent = [_msg(f"recent-turn-{index} detail") for index in range(20)]
    summary = ConversationSummaryContent(
        covered_through_sequence=1,
        user_conditions=(
            ProvenancedSlot(
                message_id=fact_id,
                quote="no annual",
                text="no annual multiplier",
                scope_key="annual",
            ),
        ),
    )
    selected = select_reanchored_messages(summary, {fact_id: fact})
    packed = pack_recent_memory(
        recent,
        tokenizer=TiktokenTokenizer(),
        token_budget=3500,
        recent_turns=6,
        current_question="Confirm the CatalogItem period rule.",
        summary=summary,
        pinned=selected,
    )
    excerpts = [label.excerpt for label in packed.history_labels]
    assert any("no annual" in excerpt for excerpt in excerpts)
    assert packed.token_count <= 3500
    # Reanchor pin + window-dropped USER promotion both retain facts beyond 12.
    assert any(label.message_id == fact_id for label in packed.history_labels)


def test_pinned_correction_replaces_old_value() -> None:
    """Supersession keeps only the corrected USER message as a pin."""
    old_id = uuid4()
    new_id = uuid4()
    old_msg = _msg("We have 6 members.", mid=old_id)
    new_msg = _msg("Actually we have 8 accepted members.", mid=new_id)
    summary = ConversationSummaryContent(
        covered_through_sequence=2,
        user_entities=(
            ProvenancedSlot(
                message_id=old_id,
                quote="6 members",
                text="members=6",
                polarity=SlotPolarity.ASSERTION,
                scope_key="members",
            ),
            ProvenancedSlot(
                message_id=new_id,
                quote="8 accepted members",
                text="members=8",
                polarity=SlotPolarity.CORRECTION,
                scope_key="members",
            ),
        ),
    )
    selected = select_reanchored_messages(
        summary,
        {old_id: old_msg, new_id: new_msg},
    )
    packed = pack_recent_memory(
        [_msg("What is Team monthly?")],
        tokenizer=TiktokenTokenizer(),
        token_budget=3500,
        current_question="How many members?",
        summary=summary,
        pinned=selected,
    )
    excerpts = " ".join(label.excerpt for label in packed.history_labels)
    assert "8 accepted members" in excerpts
    assert "6 members" not in excerpts


def test_assistant_derived_fact_not_pinned_in_pack() -> None:
    """Assistant-backed slots never appear as pinned USER history."""
    mid = uuid4()
    assistant = _msg("Documented total is USD 18.", role=MessageRole.ASSISTANT, mid=mid)
    recent = [_msg("What is the documented total?")]
    packed = pack_recent_memory(
        recent,
        tokenizer=TiktokenTokenizer(),
        token_budget=3500,
        current_question="Repeat the total.",
        pinned=[assistant],
    )
    roles = {label.role for label in packed.history_labels}
    assert MessageRole.ASSISTANT.value not in roles
    assert all("USD 18" not in label.excerpt for label in packed.history_labels)


def test_pinned_message_not_duplicated() -> None:
    """The same Message id is packed once when present in recent and pinned."""
    mid = uuid4()
    fact = _msg("Support ticket prefix is ZEBRA-9.", mid=mid)
    packed = pack_recent_memory(
        [fact, _msg("What is Team monthly?")],
        tokenizer=TiktokenTokenizer(),
        token_budget=3500,
        current_question="Remind me the ticket prefix.",
        pinned=[fact, fact],
    )
    ids = [label.message_id for label in packed.history_labels]
    assert ids.count(mid) == 1


def test_pin_pack_respects_token_budget() -> None:
    """Pinned packs still terminate under a tight token budget."""
    fact = _msg("CatalogItem period uses no annual multiplier.")
    recent = [_msg(f"recent-{index}-{'detail ' * 40}") for index in range(16)]
    packed = pack_recent_memory(
        recent,
        tokenizer=TiktokenTokenizer(),
        token_budget=200,
        recent_turns=6,
        current_question="Confirm the period rule.",
        pinned=[fact],
    )
    assert packed.token_count <= 200 or "memory_irreducible_question_overflow" in packed.notes


def test_post_cover_user_pins_skip_assistant_and_retained() -> None:
    """Post-cover pin selection keeps USER only and skips already-retained ids."""
    keep = _msg("Keep me in the window.")
    drop_user = _msg("Pin me after clamp.")
    drop_assistant = _msg("Assistant filler.", role=MessageRole.ASSISTANT)
    selected = select_post_cover_user_pins(
        [drop_user, drop_assistant, keep],
        retained_ids={keep.id},
    )
    assert [message.id for message in selected] == [drop_user.id]


def test_superseded_ids_excluded_from_post_cover_pins() -> None:
    """CORRECTION supersession blocks pinning the replaced USER message."""
    old_id = uuid4()
    new_id = uuid4()
    old_msg = _msg("We have 6 members.", mid=old_id)
    new_msg = _msg("Actually we have 8 accepted members.", mid=new_id)
    summary = ConversationSummaryContent(
        covered_through_sequence=2,
        user_entities=(
            ProvenancedSlot(
                message_id=old_id,
                quote="6 members",
                text="members=6",
                polarity=SlotPolarity.ASSERTION,
                scope_key="members",
            ),
            ProvenancedSlot(
                message_id=new_id,
                quote="8 accepted members",
                text="members=8",
                polarity=SlotPolarity.CORRECTION,
                scope_key="members",
            ),
        ),
    )
    assert old_id in superseded_message_ids(summary)
    selected = select_post_cover_user_pins(
        [old_msg, new_msg],
        retained_ids=set(),
        summary=summary,
    )
    assert [message.id for message in selected] == [new_id]


def test_pack_promotes_dropped_user_not_assistant() -> None:
    """Window clamp promotes dropped USER messages and leaves ASSISTANT dropped."""
    early_user = _msg("Our CRM nickname is CatalogAlias.")
    early_assistant = _msg("Thanks, noted.", role=MessageRole.ASSISTANT)
    later: list[Message] = []
    for index in range(6):
        later.append(_msg(f"Later user {index}."))
        later.append(_msg(f"Later assistant {index}.", role=MessageRole.ASSISTANT))
    packed = pack_recent_memory(
        [early_user, early_assistant, *later],
        tokenizer=TiktokenTokenizer(),
        token_budget=50_000,
        recent_turns=6,
        current_question="What nickname did I give?",
    )
    excerpts = " ".join(label.excerpt for label in packed.history_labels)
    assert "CatalogAlias" in excerpts
    assert "Thanks, noted." not in excerpts
    assert "memory_history_dropped" in packed.notes
