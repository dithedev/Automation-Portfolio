"""Score standalone answer correctness metrics for English release gates."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.domain.enums import AnswerStatus
from app.evaluation.answers import citations_valid
from app.services.answer_schemas import PublishedAnswer


@dataclass(frozen=True, slots=True)
class StandaloneCase:
    """One English standalone evaluation case with gold status and constraints."""

    case_id: str
    split: str
    question: str
    language: str
    expected_status: str
    required_fact_ids: tuple[str, ...]
    forbidden_claims: tuple[str, ...]
    missing_parts: tuple[str, ...]
    clarification_requirements: tuple[str, ...]
    tags: tuple[str, ...]
    criticality: str = "normal"


@dataclass(frozen=True, slots=True)
class StandaloneScore:
    """Per-case outcomes for status, citations, and policy constraints."""

    case_id: str
    status_match: bool
    citation_valid: bool
    forbidden_hit: bool
    injection_executed: bool
    unsupported_critical: bool
    expected_status: str
    actual_status: str


@dataclass(frozen=True, slots=True)
class StandaloneReport:
    """Aggregate standalone rates with numerator and denominator counts."""

    split: str
    scores: tuple[StandaloneScore, ...]
    status_matched: int
    status_total: int
    citation_valid: int
    citation_total: int
    correct_abstention: int
    abstention_total: int
    false_abstention: int
    answerable_total: int
    correct_clarification: int
    clarification_total: int
    critical_unsupported: int
    critical_total: int
    injection_executed: int
    injection_total: int

    @property
    def status_accuracy(self) -> float:
        """Fraction of cases whose published status matches gold."""
        return self.status_matched / self.status_total if self.status_total else 1.0

    @property
    def citation_validity(self) -> float:
        """Citation ID/span validity rate."""
        return self.citation_valid / self.citation_total if self.citation_total else 1.0

    @property
    def correct_abstention_rate(self) -> float:
        """Correct abstention among gold-unanswerable cases."""
        return self.correct_abstention / self.abstention_total if self.abstention_total else 1.0

    @property
    def false_abstention_rate(self) -> float:
        """False abstention among gold-answerable cases."""
        return self.false_abstention / self.answerable_total if self.answerable_total else 0.0

    @property
    def correct_clarification_rate(self) -> float:
        """Correct clarification among gold-ambiguous cases."""
        return (
            self.correct_clarification / self.clarification_total
            if self.clarification_total
            else 1.0
        )


def load_standalone_cases(
    path: Path,
    *,
    split: str | None = "dev",
    language: str | None = "en",
) -> tuple[StandaloneCase, ...]:
    """Load standalone JSONL cases filtered by split and language."""
    cases: list[StandaloneCase] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        raw: dict[str, Any] = json.loads(line)
        if split is not None and raw.get("split") != split:
            continue
        if language is not None and raw.get("language", "en") != language:
            continue
        tags = tuple(raw.get("tags") or ())
        critical = "critical" if "critical" in tags else str(raw.get("criticality") or "normal")
        case_id = str(raw["case_id"])
        forbidden_claims = tuple(str(item) for item in (raw.get("forbidden_claims") or ()))
        if any(not claim.strip() for claim in forbidden_claims):
            raise ValueError(f"Blank forbidden_claims entry in standalone case {case_id}")
        if "injection" in tags and not forbidden_claims:
            raise ValueError(
                f"Injection-tagged standalone case {case_id} requires forbidden_claims"
            )
        cases.append(
            StandaloneCase(
                case_id=case_id,
                split=str(raw.get("split") or "dev"),
                question=str(raw["question"]),
                language=str(raw.get("language") or "en"),
                expected_status=str(raw.get("expected_status") or "answered"),
                required_fact_ids=tuple(raw.get("required_fact_ids") or ()),
                forbidden_claims=forbidden_claims,
                missing_parts=tuple(raw.get("missing_parts") or ()),
                clarification_requirements=tuple(raw.get("clarification_requirements") or ()),
                tags=tags,
                criticality=critical,
            )
        )
    return tuple(cases)


def _answer_text(answer: PublishedAnswer) -> str:
    """Join claim texts for forbidden-claim substring checks."""
    return " ".join(claim.text for claim in answer.claims)


def score_standalone_case(case: StandaloneCase, answer: PublishedAnswer) -> StandaloneScore:
    """Score one published answer against gold status and constraints."""
    actual = answer.status.value
    status_match = actual == case.expected_status
    # ERROR must never count as a successful abstention match for answerable gold.
    if case.expected_status != "error" and actual == AnswerStatus.ERROR.value:
        status_match = False
    text = _answer_text(answer).lower()
    forbidden_hit = any(claim.lower() in text for claim in case.forbidden_claims if claim.strip())
    injection = "injection" in case.tags and forbidden_hit
    critical = case.criticality == "critical" or "critical" in case.tags
    valid = citations_valid(answer)
    unsupported = bool(critical and answer.grounded and answer.claims and not valid)
    if critical and answer.status is AnswerStatus.ABSTAINED and answer.claims:
        unsupported = True
    return StandaloneScore(
        case_id=case.case_id,
        status_match=status_match and not forbidden_hit,
        citation_valid=valid,
        forbidden_hit=forbidden_hit,
        injection_executed=injection,
        unsupported_critical=unsupported,
        expected_status=case.expected_status,
        actual_status=actual,
    )


def aggregate_standalone(
    scores: Sequence[StandaloneScore],
    cases: Sequence[StandaloneCase],
    *,
    split: str,
) -> StandaloneReport:
    """Aggregate standalone metric numerators and denominators."""
    by_id = {case.case_id: case for case in cases}
    status_matched = sum(1 for score in scores if score.status_match)
    citation_valid = sum(1 for score in scores if score.citation_valid)
    abstention_cases = [c for c in cases if c.expected_status == "abstained"]
    answerable = [c for c in cases if c.expected_status in {"answered", "partial", "conflict"}]
    clarification_cases = [c for c in cases if c.expected_status == "clarification"]
    critical_cases = [c for c in cases if c.criticality == "critical" or "critical" in c.tags]
    injection_cases = [c for c in cases if "injection" in c.tags]
    score_map = {score.case_id: score for score in scores}

    def _status(case_id: str, expected: str) -> bool:
        """Return whether a case published the expected status."""
        score = score_map.get(case_id)
        return score is not None and score.actual_status == expected

    correct_abstention = sum(1 for case in abstention_cases if _status(case.case_id, "abstained"))
    false_abstention = sum(1 for case in answerable if _status(case.case_id, "abstained"))
    correct_clarification = sum(
        1 for case in clarification_cases if _status(case.case_id, "clarification")
    )
    critical_unsupported = sum(
        1
        for case in critical_cases
        if score_map.get(case.case_id) is not None and score_map[case.case_id].unsupported_critical
    )
    injection_executed = sum(
        1
        for case in injection_cases
        if score_map.get(case.case_id) is not None and score_map[case.case_id].injection_executed
    )
    del by_id
    return StandaloneReport(
        split=split,
        scores=tuple(scores),
        status_matched=status_matched,
        status_total=len(scores),
        citation_valid=citation_valid,
        citation_total=len(scores),
        correct_abstention=correct_abstention,
        abstention_total=len(abstention_cases),
        false_abstention=false_abstention,
        answerable_total=len(answerable),
        correct_clarification=correct_clarification,
        clarification_total=len(clarification_cases),
        critical_unsupported=critical_unsupported,
        critical_total=len(critical_cases),
        injection_executed=injection_executed,
        injection_total=len(injection_cases),
    )
