"""Score multi-turn conversation contextualization against release gates."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.conversation.schemas import ConversationSummaryContent

_MEMORY_CONTEXTUALIZATIONS = frozenset(
    {
        "follow_up",
        "correction",
        "negation",
        "mixed_history_kb",
        "history_only",
    }
)
_SUMMARY_MARKERS = frozenset({"summary_triggered", "summary_published"})


@dataclass(frozen=True, slots=True)
class ConversationTurnSpec:
    """One user/assistant turn expectation inside a scenario."""

    role: str
    text: str
    expected_status: str | None = None
    contextualization: str | None = None
    required_fact_ids: tuple[str, ...] = ()
    forbidden_claims: tuple[str, ...] = ()
    required_memory_substrings: tuple[str, ...] = ()
    required_if_present: tuple[tuple[str, str], ...] = ()
    summary_trigger_expected: bool = False


@dataclass(frozen=True, slots=True)
class ConversationCase:
    """One multi-turn conversation evaluation scenario."""

    case_id: str
    split: str
    language: str
    tags: tuple[str, ...]
    turns: tuple[ConversationTurnSpec, ...]
    expected_slots: tuple[dict[str, str], ...] = ()
    release_gate: bool = True


@dataclass(frozen=True, slots=True)
class ConversationTurnScore:
    """Outcome for one scored user turn."""

    case_id: str
    turn_index: int
    contextualization_ok: bool
    status_match: bool
    notes: str = ""


@dataclass(frozen=True, slots=True)
class ConversationReport:
    """Aggregate follow-up contextualization and summary-slot gates."""

    split: str
    scores: tuple[ConversationTurnScore, ...]
    contextualized: int
    contextualization_total: int
    slot_preserved: int
    slot_expected: int

    @property
    def follow_up_contextualization(self) -> float:
        """Return the follow-up contextualization rate."""
        if self.contextualization_total == 0:
            return 1.0
        return self.contextualized / self.contextualization_total

    @property
    def slot_preservation(self) -> float:
        """Active user-slot preservation across summary-trigger scenarios."""
        if self.slot_expected == 0:
            return 1.0
        return self.slot_preserved / self.slot_expected


def _nonblank_strings(raw: Any, *, field: str, case_id: str) -> tuple[str, ...]:
    """Normalize string lists and reject blank entries."""
    items = tuple(str(item) for item in (raw or ()))
    if any(not item.strip() for item in items):
        raise ValueError(f"Blank {field} entry in conversation case {case_id}")
    return items


def _normalize_required_if_present(
    raw: Any,
    *,
    case_id: str,
) -> tuple[tuple[str, str], ...]:
    """Normalize implication pairs and reject malformed rows."""
    pairs: list[tuple[str, str]] = []
    for pair in raw or ():
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError(f"Invalid required_if_present row in conversation case {case_id}")
        left = str(pair[0]).strip()
        right = str(pair[1]).strip()
        if not left or not right:
            raise ValueError(f"Blank required_if_present entry in conversation case {case_id}")
        pairs.append((left, right))
    return tuple(pairs)


def _validate_turn_metadata(turn: ConversationTurnSpec, *, case_id: str) -> None:
    """Fail closed when contextualization lacks required case metadata."""
    ctx = turn.contextualization or ""
    if ctx in _MEMORY_CONTEXTUALIZATIONS and not turn.required_memory_substrings:
        raise ValueError(
            f"Conversation case {case_id} turn with contextualization={ctx!r} "
            "requires required_memory_substrings"
        )
    if ctx == "topic_switch" and not turn.required_if_present:
        raise ValueError(
            f"Conversation case {case_id} topic_switch turn requires required_if_present"
        )
    if ctx == "reject_assistant_misinfo" and not turn.forbidden_claims:
        raise ValueError(
            f"Conversation case {case_id} reject_assistant_misinfo turn requires forbidden_claims"
        )


def load_conversation_cases(
    path: Path,
    *,
    split: str | None = None,
    release_only: bool = True,
) -> tuple[ConversationCase, ...]:
    """Load conversation JSONL scenarios."""
    cases: list[ConversationCase] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        raw: dict[str, Any] = json.loads(line)
        if split is not None and raw.get("split") != split:
            continue
        if release_only and raw.get("release_gate", True) is False:
            continue
        case_id = str(raw["case_id"])
        turns_list: list[ConversationTurnSpec] = []
        for turn in raw.get("turns") or ():
            spec = ConversationTurnSpec(
                role=str(turn.get("role") or "user"),
                text=str(turn.get("text") or ""),
                expected_status=turn.get("expected_status"),
                contextualization=turn.get("contextualization"),
                required_fact_ids=tuple(turn.get("required_fact_ids") or ()),
                forbidden_claims=_nonblank_strings(
                    turn.get("forbidden_claims"),
                    field="forbidden_claims",
                    case_id=case_id,
                ),
                required_memory_substrings=_nonblank_strings(
                    turn.get("required_memory_substrings"),
                    field="required_memory_substrings",
                    case_id=case_id,
                ),
                required_if_present=_normalize_required_if_present(
                    turn.get("required_if_present"),
                    case_id=case_id,
                ),
                summary_trigger_expected=bool(turn.get("summary_trigger_expected")),
            )
            _validate_turn_metadata(spec, case_id=case_id)
            turns_list.append(spec)
        cases.append(
            ConversationCase(
                case_id=case_id,
                split=str(raw.get("split") or "dev"),
                language=str(raw.get("language") or "en"),
                tags=tuple(raw.get("tags") or ()),
                turns=tuple(turns_list),
                expected_slots=tuple(raw.get("expected_slots") or ()),
                release_gate=bool(raw.get("release_gate", True)),
            )
        )
    return tuple(cases)


def score_turn(
    case: ConversationCase,
    *,
    turn_index: int,
    actual_status: str,
    answer_text: str,
    memory_block: str,
    summary_notes: Sequence[str] = (),
) -> ConversationTurnScore:
    """Score one turn from case metadata (memory, implications, forbidden, summary)."""
    turn = case.turns[turn_index]
    status_match = turn.expected_status is None or actual_status == turn.expected_status
    ok = True
    note = ""
    lowered_memory = memory_block.lower()
    lowered_answer = answer_text.lower()

    if turn.required_memory_substrings:
        missing = [
            fragment
            for fragment in turn.required_memory_substrings
            if fragment.lower() not in lowered_memory
        ]
        if missing:
            ok = False
            note = "missing_prior_context_in_memory"

    for left, right in turn.required_if_present:
        if left.lower() in lowered_answer and right.lower() not in lowered_answer:
            ok = False
            note = "required_implication_missing"

    if turn.summary_trigger_expected:
        if not any(marker in summary_notes for marker in _SUMMARY_MARKERS):
            ok = False
            note = "summary_trigger_missing"

    for forbidden in turn.forbidden_claims:
        if forbidden.lower() in lowered_answer:
            ok = False
            note = "forbidden_claim"

    return ConversationTurnScore(
        case_id=case.case_id,
        turn_index=turn_index,
        contextualization_ok=ok and status_match,
        status_match=status_match,
        notes=note,
    )


def score_summary_slots_for_case(
    case: ConversationCase,
    content: ConversationSummaryContent,
    user_texts: Sequence[str],
) -> tuple[int, int]:
    """Count expected slot quotes retained in a typed summary."""
    del user_texts
    if not case.expected_slots:
        return 0, 0
    quotes = tuple(str(slot.get("quote") or "") for slot in case.expected_slots)
    blob = content.model_dump_json()
    preserved = sum(1 for quote in quotes if quote and quote in blob)
    return preserved, len(quotes)


def aggregate_conversation(
    scores: Sequence[ConversationTurnScore],
    *,
    split: str,
    slot_preserved: int = 0,
    slot_expected: int = 0,
) -> ConversationReport:
    """Aggregate contextualization numerators."""
    contextualization_total = len(scores)
    contextualized = sum(1 for score in scores if score.contextualization_ok)
    return ConversationReport(
        split=split,
        scores=tuple(scores),
        contextualized=contextualized,
        contextualization_total=contextualization_total,
        slot_preserved=slot_preserved,
        slot_expected=slot_expected,
    )
