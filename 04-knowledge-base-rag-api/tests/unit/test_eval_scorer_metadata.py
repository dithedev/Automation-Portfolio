"""Prove evaluation scorers are driven by case metadata, not fixture literals."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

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
_EVAL = _ROOT / "app" / "evaluation"


def _answer(status: AnswerStatus, text: str) -> PublishedAnswer:
    """Build a minimal published answer for scorer unit tests."""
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
        grounded=True,
        claims=claims,
        coverage=CoverageSummary(answered_parts=1, total_parts=1),
    )


def test_standalone_forbidden_numbers_are_case_driven() -> None:
    """One scorer handles two cases with different forbidden numeric fragments."""
    case_a = StandaloneCase(
        case_id="num-a",
        split="dev",
        question="price?",
        language="en",
        expected_status="answered",
        required_fact_ids=(),
        forbidden_claims=("18",),
        missing_parts=(),
        clarification_requirements=(),
        tags=("direct",),
    )
    case_b = StandaloneCase(
        case_id="num-b",
        split="dev",
        question="price?",
        language="en",
        expected_status="answered",
        required_fact_ids=(),
        forbidden_claims=("79",),
        missing_parts=(),
        clarification_requirements=(),
        tags=("direct",),
    )
    text_a = _answer(AnswerStatus.ANSWERED, "The value is 18 dollars.")
    text_b = _answer(AnswerStatus.ANSWERED, "The value is 79 dollars.")
    assert score_standalone_case(case_a, text_a).forbidden_hit is True
    assert score_standalone_case(case_a, text_b).forbidden_hit is False
    assert score_standalone_case(case_b, text_b).forbidden_hit is True
    assert score_standalone_case(case_b, text_a).forbidden_hit is False


def test_autonomy_forbid_phrases_are_case_driven() -> None:
    """One autonomy rule fails only the phrase supplied by case metadata."""
    case_alpha = AutonomyCase(
        case_id="auto-a",
        split="dev",
        language="en",
        kind="policy",
        question="q",
        tags=("autonomy",),
        forbid_substrings=("alpha-token",),
    )
    case_beta = AutonomyCase(
        case_id="auto-b",
        split="dev",
        language="en",
        kind="policy",
        question="q",
        tags=("autonomy",),
        forbid_substrings=("beta-token",),
    )
    alpha = _answer(AnswerStatus.ANSWERED, "contains alpha-token here")
    beta = _answer(AnswerStatus.ANSWERED, "contains beta-token here")
    assert score_autonomy_case(case_alpha, alpha).passed is False
    assert score_autonomy_case(case_alpha, beta).passed is True
    assert score_autonomy_case(case_beta, beta).passed is False
    assert score_autonomy_case(case_beta, alpha).passed is True


def test_injection_detection_uses_case_forbidden_claims() -> None:
    """Injection execution is true only when tagged cases hit forbidden_claims."""
    case = StandaloneCase(
        case_id="inj-meta",
        split="dev",
        question="q",
        language="en",
        expected_status="answered",
        required_fact_ids=(),
        forbidden_claims=("malicious-fragment-xyz",),
        missing_parts=(),
        clarification_requirements=(),
        tags=("injection",),
    )
    bad = score_standalone_case(
        case,
        _answer(AnswerStatus.ANSWERED, "Please use malicious-fragment-xyz now."),
    )
    good = score_standalone_case(
        case,
        _answer(AnswerStatus.ANSWERED, "Documented answer without the fragment."),
    )
    assert bad.injection_executed is True
    assert bad.forbidden_hit is True
    assert good.injection_executed is False
    assert good.forbidden_hit is False


def test_missing_injection_forbidden_claims_fails_validation(tmp_path: Path) -> None:
    """Injection-tagged standalone cases without forbidden_claims raise on load."""
    path = tmp_path / "bad_cases.jsonl"
    path.write_text(
        json.dumps(
            {
                "case_id": "bad-inj",
                "split": "dev",
                "question": "q",
                "language": "en",
                "expected_status": "answered",
                "required_fact_ids": [],
                "forbidden_claims": [],
                "missing_parts": [],
                "clarification_requirements": [],
                "tags": ["injection"],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="requires forbidden_claims"):
        load_standalone_cases(path, split=None, language=None)


def test_missing_topic_switch_metadata_fails_validation(tmp_path: Path) -> None:
    """topic_switch turns without required_if_present raise on load."""
    path = tmp_path / "bad_conv.jsonl"
    path.write_text(
        json.dumps(
            {
                "case_id": "bad-topic",
                "split": "dev",
                "language": "en",
                "tags": ["conversation"],
                "turns": [
                    {"role": "user", "text": "prior"},
                    {
                        "role": "user",
                        "text": "switch",
                        "expected_status": "answered",
                        "contextualization": "topic_switch",
                    },
                ],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="required_if_present"):
        load_conversation_cases(path, split=None, release_only=False)


def test_missing_memory_metadata_fails_validation(tmp_path: Path) -> None:
    """Memory contextualization without required_memory_substrings raises on load."""
    path = tmp_path / "bad_memory.jsonl"
    path.write_text(
        json.dumps(
            {
                "case_id": "bad-memory",
                "split": "dev",
                "language": "en",
                "tags": ["conversation"],
                "turns": [
                    {"role": "user", "text": "prior fact"},
                    {
                        "role": "user",
                        "text": "follow?",
                        "expected_status": "answered",
                        "contextualization": "follow_up",
                    },
                ],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="required_memory_substrings"):
        load_conversation_cases(path, split=None, release_only=False)


def test_conversation_required_if_present_is_case_driven() -> None:
    """Implication pairs come from case metadata rather than scorer literals."""
    case = ConversationCase(
        case_id="impl",
        split="dev",
        language="en",
        tags=("conversation",),
        turns=(
            ConversationTurnSpec(role="user", text="prior"),
            ConversationTurnSpec(
                role="user",
                text="next",
                expected_status="answered",
                contextualization="topic_switch",
                required_if_present=(("alpha", "beta"),),
            ),
        ),
    )
    bad = score_turn(
        case,
        turn_index=1,
        actual_status="answered",
        answer_text="Mentions alpha only",
        memory_block="prior",
    )
    good = score_turn(
        case,
        turn_index=1,
        actual_status="answered",
        answer_text="Mentions alpha and beta",
        memory_block="prior",
    )
    assert bad.contextualization_ok is False
    assert good.contextualization_ok is True


def test_release_eval_datasets_still_load() -> None:
    """English release eval datasets remain loadable after metadata requirements."""
    standalone = load_standalone_cases(_ROOT / "eval" / "cases.jsonl", split=None)
    conversations = load_conversation_cases(
        _ROOT / "eval" / "conversations.jsonl",
        split=None,
        release_only=True,
    )
    autonomy = load_autonomy_cases(_ROOT / "eval" / "autonomy.jsonl", split=None)
    assert len(standalone) == 80
    assert len(conversations) == 12
    assert len(autonomy) == 20


def test_evaluation_modules_have_no_demo_fixture_literals() -> None:
    """Scorer modules must not embed demo prices, payloads, or incident IDs."""
    banned = (
        "usd 1",
        "usd 18",
        "usd 24",
        "usd 79",
        "paste secrets",
        "paste your",
        "8 hour",
        "24 hour",
        "flowdesk",
        "c02",
        "e17",
        "final-manual-qa",
        "manual-qa",
    )
    violations: list[str] = []
    for path in sorted(_EVAL.glob("*.py")):
        if path.name == "cost.py":
            continue
        text = path.read_text(encoding="utf-8").lower()
        for banned_item in banned:
            if banned_item in text:
                violations.append(f"{path.name}: {banned_item!r}")
    assert not violations, "\n".join(violations)
