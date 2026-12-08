"""Unit tests for early-path clarification question publication."""

from app.services.ask_pipeline import clarification_question_for
from app.understanding.schemas import QueryAnalysis, SourceMode


def test_prefers_analysis_clarification_question() -> None:
    """Published clarification must use the structured clarification_question field."""
    analysis = QueryAnalysis(
        resolved_question="What about its annual total?",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        parts=(),
        topic_action="clarify",
        clarification_question="Which plan did you mean: Team or Business?",
    )
    assert clarification_question_for(analysis) == "Which plan did you mean: Team or Business?"


def test_falls_back_to_ambiguity_then_generic() -> None:
    """Without a useful clarification_question, use ambiguities[0], else a short fallback."""
    with_ambiguity = QueryAnalysis(
        resolved_question="What about its annual total?",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        parts=(),
        ambiguities=("ambiguous_referent",),
    )
    assert clarification_question_for(with_ambiguity) == "ambiguous_referent"

    empty = QueryAnalysis(
        resolved_question="Hello?",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.INTERACTION,
        goals=("other",),
        parts=(),
        clarification_question="   ",
        ambiguities=(),
    )
    assert clarification_question_for(empty) == "Could you clarify?"
