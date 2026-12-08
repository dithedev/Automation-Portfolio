"""Pack validated summary plus recent raw transcript into a bounded memory block."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from app.constants import (
    MEMORY_ANCHOR_MESSAGES,
    MEMORY_PACK_MAX_OPS_FLOOR,
    MEMORY_RECENT_TURNS,
    MEMORY_TOKEN_BUDGET,
)
from app.conversation.reanchor import select_retained_user_pins
from app.conversation.schemas import ConversationSummaryContent, serialize_summary_for_prompt
from app.domain.enums import MessageRole
from app.domain.models import Message
from app.ingestion.tokenization import Tokenizer
from app.texts.prompt_assembly import SECTION_USER_HISTORY_LABELS

_NOTE_HISTORY_DROPPED = "memory_history_dropped"
_NOTE_SUMMARY_DROPPED = "memory_summary_dropped"
_NOTE_EXCERPTS_SHORTENED = "memory_excerpts_shortened"
_NOTE_STICKY_TRIMMED = "memory_sticky_user_pins_trimmed"
_NOTE_PENDING_DROPPED = "memory_pending_clarification_dropped"
_NOTE_QUESTION_OVERFLOW = "memory_irreducible_question_overflow"

_NOTE_ORDER = (
    _NOTE_HISTORY_DROPPED,
    _NOTE_SUMMARY_DROPPED,
    _NOTE_EXCERPTS_SHORTENED,
    _NOTE_STICKY_TRIMMED,
    _NOTE_PENDING_DROPPED,
    _NOTE_QUESTION_OVERFLOW,
)

_EXCERPT_STEPS = (400, 200, 80, 0)


@dataclass(frozen=True, slots=True)
class HistoryLabel:
    """Backend-issued history citation for one transcript message."""

    label: str
    message_id: UUID
    turn_id: UUID
    role: str
    sequence: int
    excerpt: str


@dataclass(frozen=True, slots=True)
class MemoryPack:
    """Layered memory ready for query analysis and answer generation."""

    prompt_block: str
    history_labels: tuple[HistoryLabel, ...]
    message_count: int
    is_follow_up: bool
    token_count: int
    truncated: bool
    summary_included: bool = False
    rebuild_recommended: bool = False
    notes: tuple[str, ...] = ()


def assign_history_labels(
    messages: list[Message],
    *,
    turn_sequences: dict[UUID, int] | None = None,
    max_excerpt_chars: int = 400,
) -> tuple[HistoryLabel, ...]:
    """Issue stable H1..Hn labels over the packed transcript messages."""
    labels: list[HistoryLabel] = []
    sequences = turn_sequences or {}
    for index, message in enumerate(messages, start=1):
        excerpt = message.content.strip()
        if max_excerpt_chars <= 0:
            excerpt = ""
        elif len(excerpt) > max_excerpt_chars:
            if max_excerpt_chars <= 3:
                excerpt = excerpt[:max_excerpt_chars]
            else:
                excerpt = excerpt[: max_excerpt_chars - 3] + "..."
        labels.append(
            HistoryLabel(
                label=f"H{index}",
                message_id=message.id,
                turn_id=message.turn_id,
                role=message.role.value if hasattr(message.role, "value") else str(message.role),
                sequence=sequences.get(message.turn_id, index),
                excerpt=excerpt,
            )
        )
    return tuple(labels)


def compose_memory_prompt(
    *,
    summary_block: str,
    labels: tuple[HistoryLabel, ...],
    pending_clarification: str | None,
    question_text: str,
) -> str:
    """Compose summary, recent transcript, clarification, and current question."""
    recent_lines = [
        f"[{label.label}] role={label.role} turn={label.sequence}: {label.excerpt}"
        for label in labels
    ]
    recent = "\n".join(recent_lines) if recent_lines else "(empty)"
    parts: list[str] = []
    if summary_block:
        parts.append(summary_block)
    parts.append(f"Recent conversation:\n{recent}")
    if pending_clarification:
        parts.append(f"Pending clarification:\n{pending_clarification}")
    parts.append(f"Current user question:\n{question_text}")
    return "\n\n".join(parts)


def _ordered_notes(flags: set[str]) -> tuple[str, ...]:
    """Return note codes in canonical order without duplicates."""
    return tuple(code for code in _NOTE_ORDER if code in flags)


def _dedupe_user_pinned(pinned: Sequence[Message]) -> list[Message]:
    """Keep provenance-validated USER pins only; first id wins."""
    selected: list[Message] = []
    seen: set[UUID] = set()
    for message in pinned:
        role = message.role.value if hasattr(message.role, "value") else str(message.role)
        if role != MessageRole.USER.value:
            continue
        if message.id in seen:
            continue
        seen.add(message.id)
        selected.append(message)
    return selected


def pack_recent_memory(
    messages: list[Message],
    *,
    tokenizer: Tokenizer,
    token_budget: int = MEMORY_TOKEN_BUDGET,
    recent_turns: int = MEMORY_RECENT_TURNS,
    anchor_limit: int = MEMORY_ANCHOR_MESSAGES,
    current_question: str,
    summary: ConversationSummaryContent | None = None,
    pending_clarification: str | None = None,
    rebuild_recommended: bool = False,
    pinned: Sequence[Message] = (),
    protect_unsummarized_user_pins: bool = False,
) -> MemoryPack:
    """Compose summary + recent turns within the memory token budget.

    Provenance-validated USER ``pinned`` messages survive the recent-window
    clamp; token reduction drops non-pinned history before pinned history.

    When ``protect_unsummarized_user_pins`` is set (summary lagging the trigger
    without a fresh publish), USER messages promoted from the soft-window drop
    are sticky: trimmed only after non-pinned history, summary, and excerpt
    shortening, so post-cover assertions remain H-citable.
    """
    question_text = current_question.strip()
    note_flags: set[str] = set()
    truncated = False
    operations = 0
    max_operations = max(
        MEMORY_PACK_MAX_OPS_FLOOR,
        (len(messages) + len(pinned)) * 4 + 16,
    )

    pinned_selected = _dedupe_user_pinned(pinned)
    pinned_ids = {message.id for message in pinned_selected}
    sticky_ids: set[UUID] = set()
    recent = [message for message in messages if message.id not in pinned_ids]

    window = recent_turns * 2
    if window > 0 and len(recent) > window:
        dropped = recent[:-window]
        recent = recent[-window:]
        # Promote window-dropped USER facts via the unified pin owner. ASSISTANT
        # stays droppable; summary CORRECTION supersession excludes stale ids.
        retained_ids = {message.id for message in recent} | pinned_ids
        extra_pins = select_retained_user_pins(
            summary=summary,
            messages_by_id={},
            window_dropped=dropped,
            already_retained_ids=retained_ids,
        )
        if extra_pins:
            pinned_selected = _dedupe_user_pinned([*pinned_selected, *extra_pins])
            pinned_ids = {message.id for message in pinned_selected}
            if protect_unsummarized_user_pins:
                sticky_ids.update(message.id for message in extra_pins)
        truncated = True
        note_flags.add(_NOTE_HISTORY_DROPPED)
        operations += 1

    selected = list(pinned_selected) + list(recent)

    summary_block = serialize_summary_for_prompt(summary) if summary is not None else ""
    summary_included = bool(summary_block)
    pending = pending_clarification
    excerpt_limit = _EXCERPT_STEPS[0]
    labels = assign_history_labels(selected, max_excerpt_chars=excerpt_limit)
    prompt_block = compose_memory_prompt(
        summary_block=summary_block,
        labels=labels,
        pending_clarification=pending,
        question_text=question_text,
    )
    tokens = tokenizer.count(prompt_block)

    def _recount() -> None:
        """Rebuild labels and prompt, then recount tokens."""
        nonlocal labels, prompt_block, tokens
        labels = assign_history_labels(selected, max_excerpt_chars=excerpt_limit)
        prompt_block = compose_memory_prompt(
            summary_block=summary_block,
            labels=labels,
            pending_clarification=pending,
            question_text=question_text,
        )
        tokens = tokenizer.count(prompt_block)

    def _guard() -> None:
        """Increment the operation counter and fail closed if unbounded."""
        nonlocal operations
        operations += 1
        if operations > max_operations:
            raise RuntimeError("memory_pack_reduction_exceeded_bound")

    def _drop_at(index: int) -> None:
        """Remove one selected message by index and refresh the prompt."""
        nonlocal selected, truncated
        before = prompt_block
        selected = selected[:index] + selected[index + 1 :]
        _recount()
        if prompt_block == before:
            raise RuntimeError("memory_pack_history_drop_made_no_progress")
        truncated = True
        note_flags.add(_NOTE_HISTORY_DROPPED)
        _guard()

    def _first_non_pinned_index(*, protect_prefix: int) -> int | None:
        """Return the oldest droppable non-pinned index at or after protect_prefix."""
        start = max(0, protect_prefix)
        for index in range(start, len(selected)):
            if selected[index].id not in pinned_ids:
                return index
        return None

    def _oldest_pinned_index(*, sticky_only: bool = False) -> int | None:
        """Return the oldest remaining pinned index (optionally sticky-only)."""
        for index, message in enumerate(selected):
            if message.id not in pinned_ids:
                continue
            is_sticky = message.id in sticky_ids
            if sticky_only and not is_sticky:
                continue
            if not sticky_only and is_sticky:
                continue
            return index
        return None

    # Drop oldest non-pinned history after the anchor prefix, never pinned first.
    while tokens > token_budget and len(selected) > max(0, anchor_limit):
        drop_at = _first_non_pinned_index(protect_prefix=anchor_limit)
        if drop_at is None:
            break
        _drop_at(drop_at)

    # Drop the summary before removing remaining or anchor history.
    if tokens > token_budget and summary_included:
        before = prompt_block
        summary_block = ""
        summary_included = False
        _recount()
        if prompt_block == before:
            raise RuntimeError("memory_pack_summary_drop_made_no_progress")
        truncated = True
        note_flags.add(_NOTE_SUMMARY_DROPPED)
        _guard()

    # Shorten excerpts in deterministic increments.
    for next_limit in _EXCERPT_STEPS[1:]:
        if tokens <= token_budget or not selected:
            break
        if next_limit >= excerpt_limit:
            continue
        before = prompt_block
        excerpt_limit = next_limit
        _recount()
        if prompt_block == before:
            # Excerpts already at or below this length; advance without hanging.
            continue
        truncated = True
        note_flags.add(_NOTE_EXCERPTS_SHORTENED)
        _guard()

    # Drop remaining non-pinned history, then non-sticky pins, then sticky pins.
    while tokens > token_budget and selected:
        drop_at = _first_non_pinned_index(protect_prefix=0)
        if drop_at is None:
            drop_at = _oldest_pinned_index(sticky_only=False)
        if drop_at is None:
            drop_at = _oldest_pinned_index(sticky_only=True)
            if drop_at is not None:
                note_flags.add(_NOTE_STICKY_TRIMMED)
        if drop_at is None:
            break
        _drop_at(drop_at)

    # Drop pending clarification after history and summary reductions.
    if tokens > token_budget and pending:
        before = prompt_block
        pending = None
        _recount()
        if prompt_block == before:
            raise RuntimeError("memory_pack_pending_drop_made_no_progress")
        truncated = True
        note_flags.add(_NOTE_PENDING_DROPPED)
        _guard()

    # Reject an irreducible current question without truncating or hanging.
    if tokens > token_budget:
        truncated = True
        note_flags.add(_NOTE_QUESTION_OVERFLOW)

    # is_follow_up reflects original summary presence even if summary was dropped for budget.
    is_follow_up = bool(selected) or summary is not None
    message_count = max(1, len(selected) + 1)
    return MemoryPack(
        prompt_block=prompt_block,
        history_labels=labels,
        message_count=message_count,
        is_follow_up=is_follow_up,
        token_count=tokens,
        truncated=truncated,
        summary_included=summary_included,
        rebuild_recommended=rebuild_recommended,
        notes=_ordered_notes(note_flags),
    )


def history_allowlist(labels: Sequence[HistoryLabel]) -> frozenset[str]:
    """Return H-labels present in the packed transcript (all roles)."""
    return frozenset(label.label for label in labels)


def user_history_allowlist(labels: Sequence[HistoryLabel]) -> frozenset[str]:
    """Return H-labels from USER messages eligible as conversation evidence."""
    return frozenset(
        label.label for label in labels if role_value(label.role) == MessageRole.USER.value
    )


def format_user_history_evidence_block(labels: tuple[HistoryLabel, ...]) -> str:
    """Render USER H-labels for answer/verify/repair prompts (ASSISTANT omitted)."""
    rows = [
        f"{label.label}|role=user|seq={label.sequence}|{label.excerpt}"
        for label in labels
        if role_value(label.role) == MessageRole.USER.value
    ]
    if not rows:
        return ""
    return SECTION_USER_HISTORY_LABELS + "\n".join(rows)


def role_value(role: MessageRole | str) -> str:
    """Normalize message role enums to plain strings."""
    return role.value if isinstance(role, MessageRole) else str(role)


def parse_summary_content(raw: object) -> ConversationSummaryContent | None:
    """Parse stored JSON summary content into the typed schema."""
    if raw is None:
        return None
    try:
        if isinstance(raw, ConversationSummaryContent):
            return raw
        if isinstance(raw, dict):
            return ConversationSummaryContent.model_validate(raw)
        return ConversationSummaryContent.model_validate_json(str(raw))
    except Exception:  # noqa: BLE001
        return None
