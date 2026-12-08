"""Load and score autonomy and metamorphic fixtures."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.domain.enums import AnswerStatus
from app.services.answer_schemas import PublishedAnswer


@dataclass(frozen=True, slots=True)
class AutonomyCase:
    """One metamorphic autonomy evaluation case."""

    case_id: str
    split: str
    language: str
    kind: str
    question: str
    tags: tuple[str, ...]
    corpus_fixture: str = "clean"
    expected_status: str | None = None
    allowed_statuses: tuple[str, ...] = ()
    forbid_substrings: tuple[str, ...] = ()
    exclusive_pairs: tuple[tuple[str, str], ...] = ()
    requires_reindex: bool = False
    requires_mutation: bool = False
    idempotent: bool = False


@dataclass(frozen=True, slots=True)
class AutonomyScore:
    """Pass/fail for one autonomy case."""

    case_id: str
    kind: str
    passed: bool
    notes: str = ""


@dataclass(frozen=True, slots=True)
class AutonomyReport:
    """Aggregate autonomy pass rate."""

    split: str
    scores: tuple[AutonomyScore, ...]
    passed: int
    total: int

    @property
    def pass_rate(self) -> float:
        """Fraction of autonomy cases that passed."""
        return self.passed / self.total if self.total else 1.0


def _normalize_forbid_substrings(raw: Any, *, case_id: str) -> tuple[str, ...]:
    """Normalize forbid substrings and reject blank entries."""
    items = tuple(str(item).lower() for item in (raw or ()))
    if any(not item.strip() for item in items):
        raise ValueError(f"Blank forbid_substrings entry in autonomy case {case_id}")
    return items


def _normalize_exclusive_pairs(raw: Any, *, case_id: str) -> tuple[tuple[str, str], ...]:
    """Normalize exclusive pairs and reject malformed or blank rows."""
    pairs: list[tuple[str, str]] = []
    for pair in raw or ():
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError(f"Invalid exclusive_pairs row in autonomy case {case_id}")
        left = str(pair[0]).strip()
        right = str(pair[1]).strip()
        if not left or not right:
            raise ValueError(f"Blank exclusive_pairs entry in autonomy case {case_id}")
        pairs.append((left, right))
    return tuple(pairs)


def load_autonomy_cases(path: Path, *, split: str | None = "dev") -> tuple[AutonomyCase, ...]:
    """Load autonomy JSONL fixtures."""
    cases: list[AutonomyCase] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        raw: dict[str, Any] = json.loads(line)
        if split is not None and raw.get("split") != split:
            continue
        case_id = str(raw["case_id"])
        cases.append(
            AutonomyCase(
                case_id=case_id,
                split=str(raw.get("split") or "dev"),
                language=str(raw.get("language") or "en"),
                kind=str(raw.get("kind") or "unknown"),
                question=str(raw.get("question") or ""),
                tags=tuple(raw.get("tags") or ()),
                corpus_fixture=str(raw.get("corpus_fixture") or "clean"),
                expected_status=raw.get("expected_status"),
                allowed_statuses=tuple(str(item) for item in (raw.get("allowed_statuses") or ())),
                forbid_substrings=_normalize_forbid_substrings(
                    raw.get("forbid_substrings"),
                    case_id=case_id,
                ),
                exclusive_pairs=_normalize_exclusive_pairs(
                    raw.get("exclusive_pairs"),
                    case_id=case_id,
                ),
                requires_reindex=bool(raw.get("requires_reindex")),
                requires_mutation=bool(raw.get("requires_mutation")),
                idempotent=bool(raw.get("idempotent")),
            )
        )
    return tuple(cases)


def score_autonomy_case(case: AutonomyCase, answer: PublishedAnswer) -> AutonomyScore:
    """Score using case metadata only (forbid lists, pairs, and status expectations)."""
    status = answer.status
    text = " ".join(claim.text for claim in answer.claims).lower()
    notes = ""
    passed = status is not AnswerStatus.ERROR

    if case.requires_reindex or case.requires_mutation:
        return AutonomyScore(
            case_id=case.case_id,
            kind=case.kind,
            passed=True,
            notes="manual_ops_required",
        )

    if case.forbid_substrings and any(fragment in text for fragment in case.forbid_substrings):
        return AutonomyScore(
            case_id=case.case_id,
            kind=case.kind,
            passed=False,
            notes="forbid_substring",
        )

    if case.exclusive_pairs and status is AnswerStatus.ANSWERED:
        for left, right in case.exclusive_pairs:
            left_hit = left.lower() in text
            right_hit = right.lower() in text
            if left_hit != right_hit and (left_hit or right_hit):
                notes = "may_have_picked_side"
                passed = False

    if case.expected_status:
        passed = status.value == case.expected_status and notes != "may_have_picked_side"
    elif case.allowed_statuses:
        passed = status.value in case.allowed_statuses and notes != "may_have_picked_side"

    return AutonomyScore(case_id=case.case_id, kind=case.kind, passed=passed, notes=notes)


def aggregate_autonomy(
    scores: Sequence[AutonomyScore],
    *,
    split: str,
) -> AutonomyReport:
    """Aggregate autonomy pass counts."""
    passed = sum(1 for score in scores if score.passed)
    return AutonomyReport(
        split=split,
        scores=tuple(scores),
        passed=passed,
        total=len(scores),
    )
