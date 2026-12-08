"""Batch-embed and search every knowledge part with candidate attribution."""

from collections.abc import Sequence

from app.retrieval.models import RankedHit
from app.understanding.schemas import PartAnswerMode, QueryPart


def part_queries(part: QueryPart) -> tuple[str, str]:
    """Return dense and English BM25 formulations for one analysis part."""
    english = next(
        (query.text for query in part.search_queries if query.role == "english"),
        part.search_queries[-1].text,
    )
    original = next(
        (query.text for query in part.search_queries if query.role == "original"),
        english,
    )
    return original.strip(), english.strip()


def knowledge_lookup_parts(parts: Sequence[QueryPart]) -> tuple[QueryPart, ...]:
    """Return parts that own KB hybrid search and evidence-budget slots.

    ``verify_premise`` conversation recalls bind to history H-labels and must not
    displace documented_lookup evidence in the pack.
    """
    return tuple(
        part for part in parts if part.answer_mode is PartAnswerMode.DOCUMENTED_LOOKUP
    )


def collect_dense_texts(parts: Sequence[QueryPart]) -> tuple[str, ...]:
    """Deduplicate dense query texts across knowledge-lookup parts."""
    texts: list[str] = []
    for part in knowledge_lookup_parts(parts):
        original, english = part_queries(part)
        for text in (original, english):
            if text and text not in texts:
                texts.append(text)
    return tuple(texts)


def hit_part_ids(hit: RankedHit) -> tuple[str, ...]:
    """Return stable part provenance for a hit, preferring the multi-id field."""
    if hit.part_ids:
        return tuple(dict.fromkeys(hit.part_ids))
    if hit.part_id:
        return (hit.part_id,)
    return ()


def with_part_provenance(
    hit: RankedHit,
    *,
    part_ids: Sequence[str],
    query_branch_ids: Sequence[str] = (),
) -> RankedHit:
    """Stamp part and query-branch provenance without inventing duplicate ids."""
    merged_parts = tuple(dict.fromkeys([*hit_part_ids(hit), *part_ids]))
    merged_branches = tuple(dict.fromkeys([*hit.query_branch_ids, *query_branch_ids]))
    primary = merged_parts[0] if merged_parts else None
    return hit.model_copy(
        update={
            "part_id": primary,
            "part_ids": merged_parts,
            "query_branch_ids": merged_branches,
        }
    )


def attribute_hits(
    hits: Sequence[RankedHit],
    *,
    part_id: str,
    query_branch_id: str | None = None,
) -> tuple[RankedHit, ...]:
    """Stamp every hit with the originating analysis part identifier."""
    branch = (query_branch_id,) if query_branch_id else (part_id,)
    return tuple(
        with_part_provenance(hit, part_ids=(part_id,), query_branch_ids=branch) for hit in hits
    )
