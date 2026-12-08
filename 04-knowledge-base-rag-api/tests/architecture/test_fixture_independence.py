"""Verify that production modules and prompts remain fixture-independent."""

from __future__ import annotations

from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[2] / "app"
PROMPT_ROOT = APP_ROOT / "prompts"

# Production modules and prompts must remain independent of evaluation fixtures.
SCOPED_FILES = (
    APP_ROOT / "services" / "answer_schemas.py",
    APP_ROOT / "services" / "evidence_schemas.py",
    APP_ROOT / "services" / "evidence.py",
    APP_ROOT / "services" / "direct_grounded.py",
    APP_ROOT / "services" / "ask_pipeline.py",
    APP_ROOT / "services" / "query_pipeline.py",
    APP_ROOT / "services" / "conversations.py",
    APP_ROOT / "conversation" / "memory.py",
    APP_ROOT / "conversation" / "reanchor.py",
    APP_ROOT / "retrieval" / "recovery.py",
    APP_ROOT / "understanding" / "referents.py",
    APP_ROOT / "validation" / "claims.py",
    APP_ROOT / "validation" / "citations.py",
    APP_ROOT / "validation" / "numbers.py",
    APP_ROOT / "validation" / "pipeline.py",
    APP_ROOT / "validation" / "hypothesis_coverage.py",
    APP_ROOT / "validation" / "statuses.py",
    APP_ROOT / "understanding" / "validation.py",
    APP_ROOT / "understanding" / "codes.py",
    APP_ROOT / "texts" / "answering.py",
    APP_ROOT / "texts" / "prompt_assembly.py",
    APP_ROOT / "api" / "mapping.py",
    PROMPT_ROOT / "direct_grounded.txt",
    PROMPT_ROOT / "assess_evidence.txt",
    PROMPT_ROOT / "generate_answer.txt",
    PROMPT_ROOT / "verify_claims.txt",
    PROMPT_ROOT / "analyze_query.txt",
    PROMPT_ROOT / "repair_answer.txt",
    PROMPT_ROOT / "summarize_conversation.txt",
)

FORBIDDEN_FRAGMENTS = (
    "flowdesk",
    "team monthly",
    "business monthly",
    "team annual",
    "usd 24",
    "usd 79",
    "usd 240",
    "c02",
    "e17",
    "final-manual-qa",
    "not published",
    "going back",
    "what does it cost",
    "remind me which plan",
    "back to our subscription",
)


def test_production_and_prompts_avoid_fixture_overfit() -> None:
    """Production files must not embed fixture entities, numerals, or case fragments."""
    violations: list[str] = []
    for path in SCOPED_FILES:
        text = path.read_text(encoding="utf-8").lower()
        relative = path.relative_to(APP_ROOT.parent).as_posix()
        for banned in FORBIDDEN_FRAGMENTS:
            if banned in text:
                violations.append(f"{relative}: {banned!r}")
    assert not violations, "\n".join(violations)
