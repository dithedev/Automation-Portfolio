"""Select reasoning effort and call budgets from deterministic turn signals."""

from dataclasses import dataclass
from typing import Literal

Effort = Literal["none", "low", "medium"]


@dataclass(frozen=True, slots=True)
class TurnSignals:
    """Describe non-lexical signals available before or after analysis."""

    question_chars: int
    message_count: int = 1
    is_follow_up: bool = False
    part_count: int = 1
    ambiguity_count: int = 0
    risk_tag_count: int = 0
    source_mode: str = "knowledge"


@dataclass(frozen=True, slots=True)
class CallBudget:
    """Bound provider calls for the remainder of the request pipeline."""

    max_calls: int
    analysis_effort: Effort


def select_analysis_effort(signals: TurnSignals) -> Effort:
    """Raise analysis effort only for documented structural complexity."""
    if signals.is_follow_up and signals.message_count >= 2:
        return "low"
    if signals.question_chars >= 280:
        return "low"
    if signals.part_count >= 3:
        return "low"
    if signals.ambiguity_count >= 1:
        return "low"
    return "none"


def select_call_budget(signals: TurnSignals, *, analysis_effort: Effort) -> CallBudget:
    """Assign the Core call budget from generic risk and structure signals."""
    # Simple: analysis + answer = 2
    # Multi-source: + assessment = 3
    # High-risk: + verifier = 4
    # Failed validation may add one repair; hard maximum 5.
    if signals.risk_tag_count >= 2 or signals.source_mode == "mixed":
        max_calls = 5
    elif signals.part_count >= 2 or signals.risk_tag_count >= 1:
        max_calls = 4
    else:
        max_calls = 2
    return CallBudget(max_calls=max_calls, analysis_effort=analysis_effort)


def remaining_calls(budget: CallBudget, *, spent: int) -> int:
    """Return how many LLM calls remain after analysis/assessment/answer spend."""
    return max(0, budget.max_calls - max(0, spent))


def with_prior_spend(budget: CallBudget, *, prior_spent: int) -> CallBudget:
    """Expand the budget so earlier route spend (e.g. DG) does not steal FULL slots.

    ``select_call_budget`` sizes the FULL remainder. When direct-grounded already
    consumed calls then fell through, those calls must not shrink repair headroom.
    """
    extra = max(0, int(prior_spent))
    if extra == 0:
        return budget
    return CallBudget(
        max_calls=budget.max_calls + extra,
        analysis_effort=budget.analysis_effort,
    )


def repair_allowed(
    budget: CallBudget,
    *,
    spent: int,
    has_draft_claims: bool,
) -> bool:
    """Allow repair when budget remains, or one floor attempt if a draft exists.

    Conversation budgets are tight (analysis + answer). Assessment and DG can
    exhaust ``max_calls`` before repair; a draft that failed validation still
    deserves one repair attempt rather than immediate total wipe.
    """
    if remaining_calls(budget, spent=spent) >= 1:
        return True
    return bool(has_draft_claims)
