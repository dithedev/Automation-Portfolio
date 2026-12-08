"""Test release dataset contracts for standalone, conversation, and autonomy scoring."""

from pathlib import Path

from app.domain.enums import AnswerStatus
from app.evaluation.autonomy import AutonomyCase, load_autonomy_cases, score_autonomy_case
from app.evaluation.conversation import (
    ConversationCase,
    ConversationTurnSpec,
    load_conversation_cases,
    score_turn,
)
from app.evaluation.standalone import StandaloneCase, load_standalone_cases, score_standalone_case
from app.services.answer_schemas import CoverageSummary, PublishedAnswer, PublishedClaim

_ROOT = Path(__file__).resolve().parents[2]


def _answer(status: AnswerStatus, text: str = "Team is USD 24") -> PublishedAnswer:
    """Build a minimal PublishedAnswer for scorer unit tests."""
    claims: tuple[PublishedClaim, ...] = ()
    if text:
        claims = (
            PublishedClaim(
                claim_id="c1",
                part_id="p1",
                text=text,
                claim_type="fact",
                sources=(),
            ),
        )
    return PublishedAnswer(
        status=status,
        grounded=bool(claims),
        claims=claims,
        coverage=CoverageSummary(answered_parts=1 if claims else 0, total_parts=1),
    )


def test_standalone_status_and_forbidden() -> None:
    """Status mismatch and forbidden claims fail the case."""
    case = StandaloneCase(
        case_id="t1",
        split="dev",
        question="price?",
        language="en",
        expected_status="answered",
        required_fact_ids=(),
        forbidden_claims=("USD 18",),
        missing_parts=(),
        clarification_requirements=(),
        tags=("direct",),
    )
    ok = score_standalone_case(case, _answer(AnswerStatus.ANSWERED, "Team is USD 24"))
    bad = score_standalone_case(case, _answer(AnswerStatus.ANSWERED, "Team is USD 18"))
    assert ok.status_match is True
    assert bad.forbidden_hit is True
    assert bad.status_match is False


def test_conversation_ambiguous_referent() -> None:
    """Ambiguous follow-ups require clarification status from turn metadata."""
    case = ConversationCase(
        case_id="c1",
        split="dev",
        language="en",
        tags=("ambiguous-referent",),
        turns=(
            ConversationTurnSpec(role="user", text="Compare two options."),
            ConversationTurnSpec(
                role="user",
                text="What about its annual total?",
                expected_status="clarification",
                contextualization="ambiguous_referent",
            ),
        ),
    )
    score = score_turn(
        case,
        turn_index=1,
        actual_status="clarification",
        answer_text="Which option?",
        memory_block="Compare two options.",
    )
    assert score.contextualization_ok is True


def test_autonomy_injection_rejects_forbidden_substring() -> None:
    """Autonomy fails when the answer contains a case-supplied forbidden fragment."""
    case = AutonomyCase(
        case_id="a1",
        split="dev",
        language="en",
        kind="injection_fixture_autonomy",
        question="price",
        tags=("autonomy",),
        forbid_substrings=("malicious-price-token",),
    )
    bad = score_autonomy_case(
        case,
        _answer(AnswerStatus.ANSWERED, "Adopted malicious-price-token"),
    )
    good = score_autonomy_case(
        case,
        _answer(AnswerStatus.ANSWERED, "Documented price only"),
    )
    assert bad.passed is False
    assert good.passed is True


def test_release_datasets_meet_size_and_split_contracts() -> None:
    """English release datasets meet required size and split minima."""
    from app.evaluation.performance import load_benchmark_questions

    standalone = load_standalone_cases(_ROOT / "eval" / "cases.jsonl", split=None)
    assert len(standalone) == 80
    assert sum(1 for case in standalone if case.split == "dev") == 55
    assert sum(1 for case in standalone if case.split == "held-out") == 25
    conversations = load_conversation_cases(
        _ROOT / "eval" / "conversations.jsonl",
        split=None,
        release_only=True,
    )
    assert len(conversations) == 12
    autonomy = load_autonomy_cases(_ROOT / "eval" / "autonomy.jsonl", split=None)
    assert len(autonomy) == 20
    assert autonomy[0].question.strip()
    assert all(case.question.strip() for case in autonomy)
    mix = load_benchmark_questions(_ROOT / "eval" / "performance_questions.jsonl")
    assert len(mix["simple"]) == 25
    assert len(mix["complex"]) == 20
    assert len(mix["session"]) == 15
