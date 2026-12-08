"""Deduplicate, expand, and pack hydrated retrieval candidates under a token budget."""

from collections.abc import Mapping, Sequence
from uuid import UUID

from app.domain.models import Chunk
from app.ingestion.tokenization import Tokenizer
from app.retrieval.models import HydratedChunk, RankedHit
from app.retrieval.multipart import hit_part_ids, with_part_provenance


def _span_key(hit: RankedHit) -> tuple[str, str, int, int]:
    """Identify an overlapping source span for deduplication."""
    return (hit.document_id, hit.document_version, hit.start_offset, hit.end_offset)


def _merge_duplicate(existing: RankedHit, incoming: RankedHit) -> RankedHit:
    """Keep the stronger score while unioning part and query-branch provenance."""
    merged = with_part_provenance(
        existing,
        part_ids=hit_part_ids(incoming),
        query_branch_ids=incoming.query_branch_ids,
    )
    if incoming.score > existing.score:
        return merged.model_copy(
            update={
                "score": incoming.score,
                "score_type": incoming.score_type,
                "is_exception": existing.is_exception or incoming.is_exception,
            }
        )
    return merged.model_copy(
        update={"is_exception": existing.is_exception or incoming.is_exception}
    )


def dedupe_hits(hits: Sequence[RankedHit]) -> tuple[RankedHit, ...]:
    """Merge duplicate chunk ids and overlapping spans while preserving provenance."""
    by_chunk: dict[UUID, RankedHit] = {}
    by_span: dict[tuple[str, str, int, int], UUID] = {}
    order: list[UUID] = []

    for hit in hits:
        span = _span_key(hit)
        existing_chunk_id = hit.chunk_id if hit.chunk_id in by_chunk else by_span.get(span)
        if existing_chunk_id is not None:
            current = by_chunk[existing_chunk_id]
            merged = _merge_duplicate(current, hit)
            by_chunk[existing_chunk_id] = merged
            by_span[_span_key(merged)] = existing_chunk_id
            continue
        by_chunk[hit.chunk_id] = hit
        by_span[span] = hit.chunk_id
        order.append(hit.chunk_id)

    return tuple(by_chunk[chunk_id] for chunk_id in order)


def authority_rank(authority: str) -> int:
    """Order canonical evidence before guides while remaining domain-agnostic."""
    if authority == "canonical":
        return 0
    if authority == "guide":
        return 1
    return 2


def _primary_part_key(hit: RankedHit) -> str:
    """Deterministic primary part key for ordering multi-attributed hits."""
    parts = hit_part_ids(hit)
    return parts[0] if parts else ""


def sort_hits(hits: Sequence[RankedHit]) -> tuple[RankedHit, ...]:
    """Apply deterministic part → authority → source position ordering."""
    return tuple(
        sorted(
            hits,
            key=lambda hit: (
                _primary_part_key(hit),
                authority_rank(hit.authority),
                hit.document_id,
                hit.start_offset,
                -hit.score,
            ),
        )
    )


def boosted_retrieval_score(
    hit: RankedHit,
    *,
    canonical_boost: float,
) -> float:
    """Score used only for raw-retrieve truncation (not multipart fairness)."""
    bonus = 0.0
    if hit.authority == "canonical":
        bonus += canonical_boost
    return hit.score + bonus


def truncate_hits_by_score(
    hits: Sequence[RankedHit],
    *,
    limit: int,
    canonical_boost: float,
) -> tuple[RankedHit, ...]:
    """Keep the top fused hits by boosted score, then apply stable sort_hits order."""
    if limit <= 0 or not hits:
        return ()
    ranked = sorted(
        hits,
        key=lambda hit: (
            -boosted_retrieval_score(
                hit,
                canonical_boost=canonical_boost,
            ),
            authority_rank(hit.authority),
            hit.document_id,
            hit.start_offset,
        ),
    )
    return sort_hits(ranked[:limit])


def _is_recovery_hit(hit: RankedHit) -> bool:
    """True when the hit was stamped by a recovery query branch."""
    return any(
        branch == "recovery:hybrid" or branch.endswith(":recovery")
        for branch in hit.query_branch_ids
    )


def _coverage_rank(hit: RankedHit) -> tuple[int, float, int, str, int]:
    """Rank coverage candidates; prefer recovery-attributed hits for the part slot.

    Recovery extras are the sparse re-query for a gapped part. Without this
    preference, a higher-scoring primary sibling can keep the reserved slot and
    starve the recovery candidate that the gap query was meant to surface.
    """
    return (
        0 if _is_recovery_hit(hit) else 1,
        -hit.score,
        authority_rank(hit.authority),
        hit.document_id,
        hit.start_offset,
    )


def _global_rank(hit: RankedHit) -> tuple[int, float, str, int]:
    """Rank global fill candidates: authority first, then score, then source position."""
    return (authority_rank(hit.authority), -hit.score, hit.document_id, hit.start_offset)


def fair_select_hits(
    hits: Sequence[RankedHit],
    *,
    part_ids: Sequence[str],
    fused_limit: int,
) -> tuple[RankedHit, ...]:
    """Select fused candidates with per-part coverage then global fill.

    Does not invent a numeric relevance threshold. Empty parts receive no slot.
    Query-branch count does not multiply a part's weight: selection is by part id.
    """
    if fused_limit <= 0:
        return ()
    deduped = dedupe_hits(hits)
    selected: list[RankedHit] = []
    selected_ids: set[UUID] = set()

    for part_id in part_ids:
        if len(selected) >= fused_limit:
            break
        candidates = [
            hit
            for hit in deduped
            if hit.chunk_id not in selected_ids and part_id in hit_part_ids(hit)
        ]
        if not candidates:
            continue
        best = min(candidates, key=_coverage_rank)
        selected.append(best)
        selected_ids.add(best.chunk_id)

    remaining = [hit for hit in deduped if hit.chunk_id not in selected_ids]
    for hit in sorted(remaining, key=_global_rank):
        if len(selected) >= fused_limit:
            break
        selected.append(hit)
        selected_ids.add(hit.chunk_id)

    return sort_hits(selected)


def expansion_ids(
    hits: Sequence[RankedHit],
    *,
    include_parent: bool,
    neighbor_limit: int,
) -> tuple[UUID, ...]:
    """Collect parent and neighbor identifiers required for packing expansion."""
    ids: list[UUID] = []
    for hit in hits:
        ids.append(hit.chunk_id)
        if include_parent and hit.parent_chunk_id is not None:
            ids.append(hit.parent_chunk_id)
        if neighbor_limit >= 1:
            if hit.previous_chunk_id is not None:
                ids.append(hit.previous_chunk_id)
            if hit.next_chunk_id is not None:
                ids.append(hit.next_chunk_id)
    return tuple(dict.fromkeys(ids))


def hydrate_hits(
    hits: Sequence[RankedHit],
    chunks: Mapping[UUID, Chunk],
    *,
    include_parent: bool,
    neighbor_limit: int,
) -> tuple[HydratedChunk, ...]:
    """Attach canonical text to candidates and allowed expansion neighbors."""
    items: list[HydratedChunk] = []
    seen_spans: set[tuple[UUID, int, int]] = set()

    def _append(hit: RankedHit, chunk: Chunk, role: str) -> None:
        """Append one non-overlapping hydrated span with its expansion role."""
        span = (chunk.document_row_id, chunk.start_offset, chunk.end_offset)
        if span in seen_spans:
            return
        seen_spans.add(span)
        items.append(
            HydratedChunk(
                hit=hit,
                text=chunk.text,
                token_count=chunk.token_count,
                kind=chunk.kind,
                document_row_id=chunk.document_row_id,
                role=role,
            )
        )

    for hit in hits:
        candidate = chunks.get(hit.chunk_id)
        if candidate is None:
            continue
        _append(hit, candidate, "candidate")
        if include_parent and hit.parent_chunk_id is not None:
            parent = chunks.get(hit.parent_chunk_id)
            if parent is not None:
                _append(hit, parent, "parent")
        if neighbor_limit >= 1:
            if hit.previous_chunk_id is not None:
                previous = chunks.get(hit.previous_chunk_id)
                if previous is not None:
                    _append(hit, previous, "neighbor")
            if hit.next_chunk_id is not None:
                following = chunks.get(hit.next_chunk_id)
                if following is not None:
                    _append(hit, following, "neighbor")
    return tuple(items)


def pack_evidence(
    items: Sequence[HydratedChunk],
    *,
    token_budget: int,
    tokenizer: Tokenizer,
) -> tuple[tuple[HydratedChunk, ...], tuple[str, ...], int]:
    """Keep candidates within the evidence budget without dropping exceptions first.

    ``is_exception`` prefer/over-budget keep is inert while ingest leaves the
    flag false (EN lexicon tagging off); hooks stay for schema compatibility.
    """
    selected: list[HydratedChunk] = []
    discarded: list[str] = []
    used = 0

    prioritized = sorted(
        items,
        key=lambda item: (
            0 if item.hit.is_exception else 1,
            0 if item.role == "candidate" else 1,
            authority_rank(item.hit.authority),
            -item.hit.score,
            item.hit.document_id,
            item.hit.start_offset,
        ),
    )

    for item in prioritized:
        tokens = item.token_count or tokenizer.count(item.text)
        if selected and used + tokens > token_budget and not item.hit.is_exception:
            discarded.append(str(item.hit.chunk_id))
            continue
        if not selected and tokens > token_budget:
            selected.append(item)
            used += tokens
            continue
        if used + tokens > token_budget and item.hit.is_exception and selected:
            # Still keep critical exceptions even when over budget.
            selected.append(item)
            used += tokens
            continue
        if used + tokens > token_budget:
            discarded.append(str(item.hit.chunk_id))
            continue
        selected.append(item)
        used += tokens

    ordered = tuple(
        sorted(
            selected,
            key=lambda item: (
                _primary_part_key(item.hit),
                authority_rank(item.hit.authority),
                item.hit.document_id,
                item.hit.start_offset,
            ),
        )
    )
    return ordered, tuple(discarded), used
