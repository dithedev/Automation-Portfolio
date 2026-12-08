"""Deterministic ambiguous-referent force-clarify gate (typed resolution only)."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from app.conversation.memory import HistoryLabel
from app.conversation.schemas import (
    ConversationSummaryContent,
    ProvenancedSlot,
    ReferentSlot,
    SlotPolarity,
)
from app.understanding.referents import apply_force_clarify, should_force_clarify
from app.understanding.schemas import (
    PartAnswerMode,
    QueryAnalysis,
    QueryPart,
    SearchQuery,
    SourceMode,
)


def _analysis(**kwargs: Any) -> QueryAnalysis:
    """Build a knowledge analysis with optional overrides."""
    data: dict[str, Any] = {
        "resolved_question": "What about its annual total?",
        "detected_language": "en",
        "answer_language": "en",
        "source_mode": SourceMode.KNOWLEDGE,
        "goals": ("explain",),
        "parts": (
            QueryPart(
                part_id="p1",
                text="annual total",
                answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                search_queries=(SearchQuery(text="annual", language="en", role="english"),),
            ),
        ),
        "topic_action": "continue",
    }
    data.update(kwargs)
    return QueryAnalysis(**data)


def _user_h(excerpt: str, index: int = 1) -> HistoryLabel:
    """Build one USER history label (Title-Case noise must not drive clarify)."""
    return HistoryLabel(
        label=f"H{index}",
        message_id=uuid4(),
        turn_id=uuid4(),
        role="user",
        sequence=index,
        excerpt=excerpt,
    )


def _entity(text: str, *, scope: str | None = None) -> ProvenancedSlot:
    """Typed USER entity slot."""
    return ProvenancedSlot(
        message_id=uuid4(),
        quote=text,
        polarity=SlotPolarity.ASSERTION,
        scope_key=scope,
        text=text,
    )


def test_a_one_candidate_answers() -> None:
    """(a) One typed candidate → do not force clarify."""
    analysis = _analysis(
        referent_candidates=("Northwind",),
        referent_resolution="ambiguous",
    )
    question = "What about its annual total?"
    assert not should_force_clarify(analysis, question=question)
    assert apply_force_clarify(analysis, question=question).topic_action == "continue"


def test_b_two_candidates_explicit_name_answers() -> None:
    """(b) Two candidates + explicit name → answer."""
    analysis = _analysis(
        resolved_question="What is the Northwind annual total?",
        referent_candidates=("Northwind", "Contoso"),
        referent_resolution="ambiguous",
    )
    question = "What is the Northwind annual total?"
    labels = (_user_h("Compare Northwind and Contoso monthly prices."),)
    assert not should_force_clarify(analysis, question=question, history_labels=labels)
    assert apply_force_clarify(analysis, question=question, history_labels=labels).topic_action == (
        "continue"
    )


def test_c_two_candidates_typed_ambiguous_clarifies() -> None:
    """(c) Two typed candidates + referent_resolution=ambiguous → clarify."""
    analysis = _analysis(
        referent_candidates=("Northwind", "Contoso"),
        referent_resolution="ambiguous",
    )
    question = "What about its annual total?"
    forced = apply_force_clarify(analysis, question=question)
    assert should_force_clarify(analysis, question=question)
    assert forced.topic_action == "clarify"
    assert forced.referent_resolution == "ambiguous"
    assert forced.clarification_question


def test_d_two_explicit_user_facts_without_ambiguous_answers() -> None:
    """(d) Two USER facts, resolution none → answer (no EN-anaphor gate)."""
    analysis = _analysis(
        resolved_question="Remind me our CRM nickname and that we refuse annual billing.",
        referent_candidates=("Helix", "Northwind", "Contoso"),
        referent_resolution="none",
        ambiguities=("which entity?",),
    )
    question = "Remind me our CRM nickname and that we refuse annual billing."
    labels = (
        _user_h("Our CRM nickname is Helix.", 1),
        _user_h("Compare Northwind and Contoso monthly prices.", 2),
        _user_h("We do not want annual billing.", 3),
    )
    assert not should_force_clarify(analysis, question=question, history_labels=labels)
    assert apply_force_clarify(analysis, question=question, history_labels=labels).topic_action == (
        "continue"
    )


def test_e_title_case_command_does_not_invent_entity() -> None:
    """(e) Title-Case words in history alone must not create competitors for clarify."""
    analysis = _analysis(referent_resolution="ambiguous", referent_candidates=())
    question = "What about its annual total?"
    labels = (_user_h("Please Compare Northwind Versus Contoso Plans Monthly.", 1),)
    assert not should_force_clarify(analysis, question=question, history_labels=labels)
    summary = ConversationSummaryContent(
        covered_through_sequence=1,
        user_entities=(_entity("Northwind"), _entity("Contoso")),
    )
    assert should_force_clarify(analysis, question=question, history_labels=labels, summary=summary)


def test_f_ambiguities_without_typed_ambiguous_do_not_force() -> None:
    """(f) Nonempty ambiguities without referent_resolution=ambiguous → no force."""
    analysis = _analysis(
        resolved_question="Continue please.",
        ambiguities=("which plan?",),
        referent_candidates=("Northwind", "Contoso"),
        referent_resolution="none",
    )
    forced = apply_force_clarify(analysis, question="Continue please.")
    assert not should_force_clarify(analysis, question="Continue please.")
    assert forced.topic_action == "continue"


def test_anaphor_alone_without_typed_ambiguous_does_not_force() -> None:
    """English anaphor + candidates without typed ambiguous resolution → no force."""
    analysis = _analysis(
        referent_candidates=("Northwind", "Contoso"),
        referent_resolution="none",
    )
    question = "What about its annual total?"
    assert not should_force_clarify(analysis, question=question)
    assert apply_force_clarify(analysis, question=question).topic_action == "continue"


def test_typed_ambiguous_without_anaphor_still_forces() -> None:
    """Typed ambiguous + ≥2 competitors forces even without EN anaphor surface form."""
    analysis = _analysis(
        resolved_question="Remind me the plan details.",
        referent_resolution="ambiguous",
        referent_candidates=("Helix", "Northwind"),
    )
    question = "Remind me the plan details."
    assert should_force_clarify(analysis, question=question)
    forced = apply_force_clarify(analysis, question=question)
    assert forced.topic_action == "clarify"


def test_summary_referent_slots_are_typed_competitors() -> None:
    """Summary ReferentSlot descriptions count as typed competitors."""
    analysis = _analysis(referent_resolution="ambiguous", referent_candidates=())
    summary = ConversationSummaryContent(
        covered_through_sequence=2,
        referents=(
            ReferentSlot(message_id=uuid4(), quote="Helix", description="Helix"),
            ReferentSlot(message_id=uuid4(), quote="Atlas", description="Atlas"),
        ),
    )
    question = "What about its rate limit?"
    assert should_force_clarify(analysis, question=question, summary=summary)
