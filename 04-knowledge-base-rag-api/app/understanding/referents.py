"""Deterministic ambiguous-referent force-clarify using typed USER state."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from app.conversation.schemas import ConversationSummaryContent
from app.understanding.schemas import QueryAnalysis


def typed_competitors(
    *,
    referent_candidates: Iterable[str] = (),
    summary: ConversationSummaryContent | None = None,
) -> tuple[str, ...]:
    """Authoritative competitor set from typed slots only (no Title-Case scrape)."""
    names: set[str] = set()
    for item in referent_candidates:
        cleaned = (item or "").strip()
        if cleaned:
            names.add(cleaned)
    if summary is not None:
        for slot in (
            *summary.user_entities,
            *summary.user_conditions,
            *summary.discussed_topics,
        ):
            text = (slot.text or "").strip()
            if text:
                names.add(text)
            scope = (slot.scope_key or "").strip()
            if scope:
                names.add(scope)
        for ref in summary.referents:
            description = (ref.description or "").strip()
            if description:
                names.add(description)
    return tuple(sorted(names, key=str.lower))


def competitors_from_user_memory(
    *,
    history_labels: Sequence[object] = (),
    summary: ConversationSummaryContent | None = None,
    referent_candidates: Iterable[str] = (),
) -> tuple[str, ...]:
    """Build competitors from typed candidates and summary slots only.

    ``history_labels`` is accepted for call-site compatibility but is not used:
    Title-Case scrape of recent USER text must not authoritatively drive clarify.
    """
    del history_labels  # explicit: raw history scrape is not authoritative
    return typed_competitors(
        referent_candidates=referent_candidates,
        summary=summary,
    )


def uniquely_names_one(question: str, competitors: Sequence[str]) -> str | None:
    """Return the single competitor named in the question, else None."""
    hits = [
        name
        for name in competitors
        if re.search(rf"\b{re.escape(name)}\b", question or "", flags=re.IGNORECASE)
    ]
    if len(hits) == 1:
        return hits[0]
    return None


def should_force_clarify(
    analysis: QueryAnalysis,
    *,
    question: str,
    history_labels: Sequence[object] = (),
    summary: ConversationSummaryContent | None = None,
) -> bool:
    """Force clarify only on typed ambiguous resolution with ≥2 competitors.

    Does **not** force on:
    - English anaphor regex alone
    - nonempty ``ambiguities`` alone
    - ``referent_candidates >= 2`` alone without ``referent_resolution=ambiguous``
    - Title-Case tokens scraped from USER history
    """
    del history_labels
    if analysis.topic_action == "clarify":
        return False
    if analysis.referent_resolution != "ambiguous":
        return False
    competitors = typed_competitors(
        referent_candidates=analysis.referent_candidates,
        summary=summary,
    )
    if uniquely_names_one(question, competitors) is not None:
        return False
    return len(competitors) >= 2


def apply_force_clarify(
    analysis: QueryAnalysis,
    *,
    question: str,
    history_labels: Sequence[object] = (),
    summary: ConversationSummaryContent | None = None,
) -> QueryAnalysis:
    """Force clarify when the deterministic gate fires; otherwise return analysis."""
    if not should_force_clarify(
        analysis,
        question=question,
        history_labels=history_labels,
        summary=summary,
    ):
        return analysis
    competitors = typed_competitors(
        referent_candidates=analysis.referent_candidates,
        summary=summary,
    )
    options = " or ".join(competitors[:4])
    clarification = (
        analysis.clarification_question.strip()
        if analysis.clarification_question and analysis.clarification_question.strip()
        else f"Which did you mean: {options}?"
    )
    candidates = analysis.referent_candidates or competitors[:4]
    return analysis.model_copy(
        update={
            "topic_action": "clarify",
            "referent_resolution": "ambiguous",
            "referent_candidates": tuple(candidates),
            "clarification_question": clarification,
            "ambiguities": analysis.ambiguities or ("ambiguous_referent",),
        }
    )
