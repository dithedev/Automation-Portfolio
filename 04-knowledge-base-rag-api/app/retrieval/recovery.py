"""Build bounded recovery query targets for multi-part retrieval gaps."""

from __future__ import annotations

from collections.abc import Sequence

from app.understanding.schemas import QueryPart


def _english_query(part: QueryPart) -> str:
    """Return the english (or last) search formulation for one part."""
    english = next(
        (query.text for query in part.search_queries if query.role == "english"),
        part.search_queries[-1].text,
    )
    return english.strip()


def build_recovery_query_targets(
    parts: Sequence[QueryPart],
    *,
    lookup_gaps: Sequence[str],
    need_recovery_part_ids: Sequence[str],
    recovery_queries: Sequence[str] = (),
    max_queries: int = 2,
) -> tuple[tuple[str, str], ...]:
    """Select up to ``max_queries`` ``(part_id, query)`` pairs for recovery search.

    Documented-lookup gaps without covering support are prioritized so their
    hybrid recovery hits can be fair-selected under the real analysis part_id.
    Remaining slots fill from other ``need_recovery`` parts, then assessment
    ``recovery_queries`` text when no part mapping remains.
    """
    if max_queries <= 0:
        return ()
    by_id = {part.part_id: part for part in parts}
    selected: list[tuple[str, str]] = []
    seen_parts: set[str] = set()

    def _append(part_id: str, query: str) -> bool:
        """Append one unique part target; return True when the budget is full."""
        text = query.strip()
        if not text or part_id in seen_parts:
            return len(selected) >= max_queries
        selected.append((part_id, text))
        seen_parts.add(part_id)
        return len(selected) >= max_queries

    for part_id in lookup_gaps:
        part = by_id.get(part_id)
        if part is None:
            continue
        if _append(part_id, _english_query(part)):
            return tuple(selected)

    need_set = set(need_recovery_part_ids)
    for part in parts:
        if part.part_id not in need_set or part.part_id in seen_parts:
            continue
        if _append(part.part_id, _english_query(part)):
            return tuple(selected)

    for query in recovery_queries:
        text = query.strip()
        if not text:
            continue
        unused = next(
            (part.part_id for part in parts if part.part_id not in seen_parts),
            None,
        )
        if unused is None:
            break
        if _append(unused, text):
            return tuple(selected)

    return tuple(selected)


def lookup_gaps_for_empty_force_targets(
    parts: Sequence[QueryPart],
    lookup_gaps: Sequence[str],
    *,
    force_recovery: bool,
    has_recovery_targets: bool,
) -> tuple[str, ...] | None:
    """Return expanded lookup_gaps only when force recovery produced no targets.

    Without ``force_recovery``, empty targets must not expand to every analysis
    part (VP-only ``need_recovery`` must not burn a KB recovery pass).
    """
    if has_recovery_targets or not force_recovery:
        return None
    if lookup_gaps:
        return tuple(lookup_gaps)
    return tuple(part.part_id for part in parts)
