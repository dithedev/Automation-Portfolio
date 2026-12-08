"""Unit coverage for terminating memory-pack reduction (M1)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from app.conversation.memory import (
    compose_memory_prompt,
    pack_recent_memory,
)
from app.conversation.schemas import ConversationSummaryContent, ProvenancedSlot
from app.domain.enums import MessageRole
from app.domain.models import Message
from app.ingestion.tokenization import TiktokenTokenizer


def _message(content: str, *, role: MessageRole = MessageRole.USER) -> Message:
    """Build one transcript message for packing fixtures."""
    return Message(
        id=uuid4(),
        session_id=uuid4(),
        turn_id=uuid4(),
        role=role,
        content=content,
        created_at=datetime.now(UTC),
    )


def _summary(
    *,
    topic: str = "widgets",
    quote: str = "Acme widget",
    text: str | None = None,
    pad: int = 0,
) -> ConversationSummaryContent:
    """Build a typed summary; pad ambiguities to inflate serialized size."""
    body = (text if text is not None else quote)[:500]
    ambiguities = tuple(f"ambiguity-{index}-{'x' * 80}" for index in range(pad))
    return ConversationSummaryContent(
        covered_through_sequence=1,
        active_topic=topic if pad == 0 else topic + ("Y" * min(pad * 20, 2000)),
        user_entities=(
            ProvenancedSlot(
                message_id=uuid4(),
                quote=quote[:400],
                text=body,
            ),
        ),
        ambiguities=ambiguities,
    )


def _question_occurrences(prompt: str, question: str) -> int:
    """Count exact current-question blocks in a pack prompt."""
    marker = f"Current user question:\n{question}"
    return prompt.count(marker)


def test_ordinary_pack_under_budget() -> None:
    """Under-budget packs keep summary and recent layers."""
    tok = TiktokenTokenizer()
    packed = pack_recent_memory(
        [_message("What is the Acme widget monthly fee?")],
        tokenizer=tok,
        token_budget=3500,
        current_question="and the annual total?",
        summary=_summary(),
    )
    assert packed.truncated is False
    assert packed.summary_included is True
    assert packed.notes == ()
    assert "Validated conversation summary:" in packed.prompt_block
    assert packed.token_count <= 3500


def test_many_recent_messages_soft_window() -> None:
    """Long transcripts clamp ASSISTANT via the window; USER facts are promoted."""
    tok = TiktokenTokenizer()
    messages: list[Message] = []
    for index in range(20):
        messages.append(_message(f"user-turn-{index} widget detail"))
        messages.append(_message(f"assistant-turn-{index} ack", role=MessageRole.ASSISTANT))
    packed = pack_recent_memory(
        messages,
        tokenizer=tok,
        token_budget=3500,
        recent_turns=6,
        current_question="follow up?",
    )
    excerpts = " ".join(label.excerpt for label in packed.history_labels)
    assert "user-turn-0 widget detail" in excerpts
    assert "assistant-turn-0 ack" not in excerpts
    assistant_labels = [label for label in packed.history_labels if label.role == "assistant"]
    assert len(assistant_labels) <= 6
    assert packed.truncated is True
    assert "memory_history_dropped" in packed.notes


def test_len_above_anchor_limit_reduces() -> None:
    """Over-budget packs with more than anchors drop non-anchor history."""
    tok = TiktokenTokenizer()
    messages = [_message(("alpha " * 60) + f"n{i}") for i in range(8)]
    packed = pack_recent_memory(
        messages,
        tokenizer=tok,
        token_budget=400,
        anchor_limit=3,
        current_question="q?",
        summary=None,
    )
    assert packed.truncated is True
    assert len(packed.history_labels) < 8
    assert packed.token_count <= 400 or "memory_irreducible_question_overflow" in packed.notes


def test_len_equal_anchor_limit_terminates() -> None:
    """Equal-to-anchor over-budget packs terminate via later stages."""
    tok = TiktokenTokenizer()
    messages = [_message(("beta " * 80) + f"a{i}") for i in range(3)]
    packed = pack_recent_memory(
        messages,
        tokenizer=tok,
        token_budget=120,
        anchor_limit=3,
        current_question="short?",
    )
    assert packed.truncated is True
    assert isinstance(packed.prompt_block, str)


def test_len_below_anchor_limit_terminates() -> None:
    """Fewer-than-anchor over-budget packs terminate without hanging."""
    tok = TiktokenTokenizer()
    messages = [_message(("gamma " * 100) + "only"), _message(("delta " * 100) + "two")]
    packed = pack_recent_memory(
        messages,
        tokenizer=tok,
        token_budget=100,
        anchor_limit=3,
        current_question="ok?",
    )
    assert packed.truncated is True


def test_one_huge_history_message() -> None:
    """A single oversized history message is reduced or dropped safely."""
    tok = TiktokenTokenizer()
    packed = pack_recent_memory(
        [_message("huge " * 2000)],
        tokenizer=tok,
        token_budget=50,
        current_question="next?",
    )
    assert packed.truncated is True
    assert "Current user question:\nnext?" in packed.prompt_block
    assert (
        "memory_excerpts_shortened" in packed.notes
        or "memory_history_dropped" in packed.notes
        or "memory_irreducible_question_overflow" in packed.notes
    )


def test_huge_summary_keeps_small_recent_history() -> None:
    """Huge summary is dropped before wiping a small recent window."""
    tok = TiktokenTokenizer()
    huge = _summary(quote="Acme", pad=40)
    recent = [_message("small recent one"), _message("small recent two")]
    packed = pack_recent_memory(
        recent,
        tokenizer=tok,
        token_budget=250,
        anchor_limit=3,
        current_question="keep recent?",
        summary=huge,
    )
    assert packed.truncated is True
    assert "memory_summary_dropped" in packed.notes
    assert packed.summary_included is False
    # Recent history should still be present after summary drop when budget allows.
    assert "small recent" in packed.prompt_block or len(packed.history_labels) > 0


def test_huge_history_without_summary_terminates() -> None:
    """Oversized history alone always finishes packing."""
    tok = TiktokenTokenizer()
    messages = [_message(("hist " * 200) + f"m{i}") for i in range(10)]
    packed = pack_recent_memory(
        messages,
        tokenizer=tok,
        token_budget=150,
        current_question="done?",
        summary=None,
    )
    assert packed.truncated is True
    assert "memory_summary_dropped" not in packed.notes


def test_pending_clarification_dropped_after_history_summary() -> None:
    """Pending clarification is removed only after earlier reduction stages."""
    tok = TiktokenTokenizer()
    packed = pack_recent_memory(
        [_message("clarification context " * 40)],
        tokenizer=tok,
        token_budget=80,
        current_question="q",
        summary=_summary(pad=20),
        pending_clarification="Which widget variant?",
    )
    assert packed.truncated is True
    if "memory_pending_clarification_dropped" in packed.notes:
        # Earlier codes must appear before pending when both present.
        ordered = [n for n in packed.notes if n.startswith("memory_")]
        assert (
            ordered.index("memory_pending_clarification_dropped")
            > ordered.index("memory_summary_dropped")
            or "memory_history_dropped" in ordered
        )


def test_notes_deduped_ordered_and_content_free() -> None:
    """Notes stay deduped, ordered, and free of user text."""
    tok = TiktokenTokenizer()
    question = "UNIQUE_QUESTION_XYZ"
    packed = pack_recent_memory(
        [_message(("pad " * 100) + str(i)) for i in range(6)],
        tokenizer=tok,
        token_budget=50,
        current_question=question,
        summary=_summary(pad=25),
        pending_clarification="PENDING_UNIQUE",
    )
    assert len(packed.notes) == len(set(packed.notes))
    allowed = {
        "memory_history_dropped",
        "memory_summary_dropped",
        "memory_excerpts_shortened",
        "memory_pending_clarification_dropped",
        "memory_irreducible_question_overflow",
    }
    assert set(packed.notes) <= allowed
    order = {
        code: index
        for index, code in enumerate(
            [
                "memory_history_dropped",
                "memory_summary_dropped",
                "memory_excerpts_shortened",
                "memory_pending_clarification_dropped",
                "memory_irreducible_question_overflow",
            ]
        )
    }
    positions = [order[n] for n in packed.notes]
    assert positions == sorted(positions)
    joined = " ".join(packed.notes)
    assert question not in joined
    assert "PENDING_UNIQUE" not in joined
    assert "ENTITY" not in joined


def test_budget_smaller_than_question_preserves_bytes() -> None:
    """Irreducible question packs keep the stripped question unchanged."""
    tok = TiktokenTokenizer()
    raw = "  VERY_LONG_QUESTION_" + ("x" * 200) + "  "
    expected = raw.strip()
    packed = pack_recent_memory(
        [],
        tokenizer=tok,
        token_budget=5,
        current_question=raw,
    )
    assert packed.truncated is True
    assert "memory_irreducible_question_overflow" in packed.notes
    assert _question_occurrences(packed.prompt_block, expected) == 1
    assert expected in packed.prompt_block


def test_tiny_budget_terminates() -> None:
    """Extremely small budgets still return a pack."""
    tok = TiktokenTokenizer()
    packed = pack_recent_memory(
        [_message("a"), _message("b"), _message("c")],
        tokenizer=tok,
        token_budget=1,
        current_question="z",
    )
    assert packed.prompt_block.endswith("Current user question:\nz") or (
        "Current user question:\nz" in packed.prompt_block
    )


def test_question_byte_identical_and_once() -> None:
    """Final prompt contains the stripped question exactly once."""
    tok = TiktokenTokenizer()
    raw = "  keep me exact  "
    expected = raw.strip()
    packed = pack_recent_memory(
        [_message("history")],
        tokenizer=tok,
        token_budget=3500,
        current_question=raw,
        summary=_summary(),
    )
    assert _question_occurrences(packed.prompt_block, expected) == 1


def test_pack_is_deterministic() -> None:
    """Identical inputs yield identical packs across calls."""
    tok = TiktokenTokenizer()
    messages = [_message("same history line"), _message("second line")]
    summary = _summary()
    first = pack_recent_memory(
        messages,
        tokenizer=tok,
        token_budget=500,
        current_question="same?",
        summary=summary,
        pending_clarification="Which one?",
        anchor_limit=3,
    )
    second = pack_recent_memory(
        messages,
        tokenizer=tok,
        token_budget=500,
        current_question="same?",
        summary=summary,
        pending_clarification="Which one?",
        anchor_limit=3,
    )
    assert first.prompt_block == second.prompt_block
    assert first.notes == second.notes
    assert first.truncated == second.truncated
    assert first.token_count == second.token_count


def test_operation_bound_via_notes_and_structure() -> None:
    """Reduction finishes with a finite notes/history structure (no wall clock)."""
    tok = TiktokenTokenizer()
    packed = pack_recent_memory(
        [_message(("bound " * 50) + str(i)) for i in range(20)],
        tokenizer=tok,
        token_budget=100,
        recent_turns=6,
        current_question="end",
        summary=_summary(pad=30),
    )
    assert len(packed.notes) <= 5
    assert len(packed.history_labels) <= 12


def test_truncated_for_summary_drop() -> None:
    """Dropping summary alone marks truncated."""
    tok = TiktokenTokenizer()
    packed = pack_recent_memory(
        [_message("tiny")],
        tokenizer=tok,
        token_budget=200,
        current_question="q",
        summary=_summary(pad=50),
    )
    if "memory_summary_dropped" in packed.notes:
        assert packed.truncated is True
        assert packed.summary_included is False


def test_compose_changes_when_summary_removed() -> None:
    """Removing summary changes the composed prompt."""
    labels = pack_recent_memory(
        [_message("line")],
        tokenizer=TiktokenTokenizer(),
        token_budget=3500,
        current_question="q",
    ).history_labels
    with_summary = compose_memory_prompt(
        summary_block="Validated conversation summary:\nactive_topic=x",
        labels=labels,
        pending_clarification=None,
        question_text="q",
    )
    without = compose_memory_prompt(
        summary_block="",
        labels=labels,
        pending_clarification=None,
        question_text="q",
    )
    assert with_summary != without


def test_whitespace_question_uses_strip_contract() -> None:
    """Whitespace-only questions keep the existing strip contract."""
    tok = TiktokenTokenizer()
    packed = pack_recent_memory(
        [],
        tokenizer=tok,
        token_budget=3500,
        current_question="   ",
    )
    assert "Current user question:\n" in packed.prompt_block
    assert packed.prompt_block.endswith("Current user question:\n")


def test_sticky_unsummarized_user_pins_survive_long_question_budget() -> None:
    """Window-dropped USER pins stay H-citable when summary lag protection is on."""
    tok = TiktokenTokenizer()
    marker = "Our CRM nickname is HELIX."
    early_user = _message(marker)
    transcript: list[Message] = [early_user, _message("ack early", role=MessageRole.ASSISTANT)]
    for index in range(8):
        transcript.append(_message(f"later user turn {index} with padding {'pad ' * 40}"))
        transcript.append(
            _message(f"later assistant turn {index}", role=MessageRole.ASSISTANT)
        )
    long_question = (
        "Summarize: planned members, integrations, monthly price, webhook rate, "
        "refund topic touched, nickname, and billing preference. " + ("detail " * 80)
    )
    packed = pack_recent_memory(
        transcript,
        tokenizer=tok,
        token_budget=900,
        recent_turns=6,
        current_question=long_question,
        summary=_summary(pad=5),
        protect_unsummarized_user_pins=True,
    )
    excerpts = " ".join(label.excerpt for label in packed.history_labels)
    assert "HELIX" in excerpts
    assert any(label.message_id == early_user.id for label in packed.history_labels)


def test_sticky_trim_note_only_when_sticky_pins_are_cut() -> None:
    """Sticky trim note appears only after non-sticky reductions are exhausted."""
    tok = TiktokenTokenizer()
    marker = "Our CRM nickname is HELIX."
    early_user = _message(marker)
    # Caller pin (non-sticky) plus window-dropped sticky pin under tiny budget.
    caller_pin = _message("Pinned plan preference: monthly only. " + ("x" * 200))
    transcript: list[Message] = [early_user, _message("ack early", role=MessageRole.ASSISTANT)]
    for index in range(10):
        transcript.append(_message(f"later user turn {index} with padding {'pad ' * 50}"))
        transcript.append(
            _message(f"later assistant turn {index}", role=MessageRole.ASSISTANT)
        )
    packed = pack_recent_memory(
        transcript,
        tokenizer=tok,
        token_budget=120,
        recent_turns=6,
        current_question="Summarize nickname and billing preference. " + ("q" * 200),
        pinned=(caller_pin,),
        protect_unsummarized_user_pins=True,
    )
    # Extreme pressure may trim sticky pins; the note records that path.
    if not any(label.message_id == early_user.id for label in packed.history_labels):
        assert "memory_sticky_user_pins_trimmed" in packed.notes
    else:
        assert "HELIX" in " ".join(label.excerpt for label in packed.history_labels)
