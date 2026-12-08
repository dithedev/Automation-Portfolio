"""Verify dedup, expansion selection, and budget packing invariants."""

from datetime import UTC, datetime
from uuid import uuid4

from app.domain.models import Chunk
from app.retrieval.models import HydratedChunk, RankedHit, ScoreType
from app.retrieval.packing import (
    dedupe_hits,
    expansion_ids,
    hydrate_hits,
    pack_evidence,
    truncate_hits_by_score,
)


class WordTokenizer:
    """Count whitespace-separated tokens for packing tests."""

    def count(self, text: str) -> int:
        """Return a compact deterministic token count."""
        return len(text.split())


def _hit(*, exception: bool = False, start: int = 0) -> RankedHit:
    """Build one ranked hit with neighbor links."""
    chunk_id = uuid4()
    return RankedHit(
        chunk_id=chunk_id,
        score=1.0,
        score_type=ScoreType.RRF,
        generation_id=uuid4(),
        document_id="plans-overview",
        document_version="1.0",
        section_id=uuid4(),
        section_anchor="plan-table",
        heading_path=("Plans",),
        parent_chunk_id=uuid4(),
        previous_chunk_id=uuid4(),
        next_chunk_id=uuid4(),
        authority="canonical",
        content_hash="a" * 64,
        start_offset=start,
        end_offset=start + 10,
        is_exception=exception,
    )


def test_dedupe_hits_by_chunk_and_span() -> None:
    """Merge duplicate chunk ids and identical source spans, keeping best score."""
    first = _hit(start=0)
    duplicate_id = first.model_copy(update={"score": 0.5, "part_id": "p2", "part_ids": ("p2",)})
    overlapping = first.model_copy(update={"chunk_id": uuid4(), "score": 0.2})
    unique = _hit(start=20)
    merged = dedupe_hits((first, duplicate_id, overlapping, unique))
    assert len(merged) == 2
    assert merged[0].chunk_id == first.chunk_id
    assert merged[0].score == 1.0
    assert merged[1].chunk_id == unique.chunk_id


def test_expansion_and_hydrate_include_parent_and_neighbors() -> None:
    """Request and attach parent/neighbor text without duplicating spans."""
    hit = _hit()
    assert hit.parent_chunk_id is not None
    assert hit.previous_chunk_id is not None
    assert hit.next_chunk_id is not None
    ids = expansion_ids((hit,), include_parent=True, neighbor_limit=1)
    assert hit.chunk_id in ids
    assert hit.parent_chunk_id in ids
    assert hit.previous_chunk_id in ids

    now = datetime.now(UTC)
    scope = {
        "corpus_id": uuid4(),
        "generation_id": hit.generation_id,
    }
    chunks = {
        hit.chunk_id: Chunk(
            **scope,
            id=hit.chunk_id,
            document_row_id=uuid4(),
            section_id=hit.section_id,
            parent_chunk_id=hit.parent_chunk_id,
            kind="child",
            start_offset=hit.start_offset,
            end_offset=hit.end_offset,
            text="candidate text",
            content_hash=hit.content_hash,
            token_count=2,
            created_at=now,
        ),
        hit.parent_chunk_id: Chunk(
            **scope,
            id=hit.parent_chunk_id,
            document_row_id=uuid4(),
            section_id=hit.section_id,
            parent_chunk_id=None,
            kind="parent",
            start_offset=0,
            end_offset=40,
            text="parent text",
            content_hash="b" * 64,
            token_count=2,
            created_at=now,
        ),
        hit.previous_chunk_id: Chunk(
            **scope,
            id=hit.previous_chunk_id,
            document_row_id=uuid4(),
            section_id=hit.section_id,
            parent_chunk_id=hit.parent_chunk_id,
            kind="child",
            start_offset=50,
            end_offset=60,
            text="previous text",
            content_hash="c" * 64,
            token_count=2,
            created_at=now,
        ),
    }
    hydrated = hydrate_hits((hit,), chunks, include_parent=True, neighbor_limit=1)
    roles = {item.role for item in hydrated}
    assert roles >= {"candidate", "parent", "neighbor"}


def test_pack_keeps_exceptions_under_budget_pressure() -> None:
    """Prefer retaining exception candidates when the token budget is tight."""
    ordinary = HydratedChunk(
        hit=_hit(exception=False, start=0),
        text="one two three four five six",
        token_count=6,
        kind="child",
        document_row_id=uuid4(),
        role="candidate",
    )
    exception = HydratedChunk(
        hit=_hit(exception=True, start=10),
        text="except this rule",
        token_count=3,
        kind="child",
        document_row_id=uuid4(),
        role="candidate",
    )
    packed, discarded, used = pack_evidence(
        (ordinary, exception),
        token_budget=8,
        tokenizer=WordTokenizer(),
    )
    assert any(item.hit.is_exception for item in packed)
    assert used >= 3
    assert isinstance(discarded, tuple)


def test_truncate_hits_by_score_keeps_high_rrf_over_early_doc_order() -> None:
    """Raw truncate must prefer boosted score, not authority/doc-order-first slicing."""
    low_early = _hit(start=0).model_copy(
        update={"score": 0.1, "document_id": "aaa", "authority": "guide"}
    )
    high_late = _hit(start=100).model_copy(
        update={"score": 0.9, "document_id": "zzz", "authority": "guide"}
    )
    kept = truncate_hits_by_score(
        (low_early, high_late),
        limit=1,
        canonical_boost=0.05,
    )
    assert len(kept) == 1
    assert kept[0].chunk_id == high_late.chunk_id


def test_truncate_hits_by_score_prefers_canonical_boost_only() -> None:
    """Canonical boost can rescue near-tied scores; no exception lexicon boost."""
    guide = _hit(start=0).model_copy(
        update={"score": 0.50, "authority": "guide", "document_id": "guide-doc"}
    )
    canonical = _hit(start=10).model_copy(
        update={"score": 0.47, "authority": "canonical", "document_id": "canon-doc"}
    )
    exception = _hit(exception=True, start=20).model_copy(
        update={"score": 0.44, "authority": "guide", "document_id": "exc-doc"}
    )
    kept = truncate_hits_by_score(
        (guide, canonical, exception),
        limit=2,
        canonical_boost=0.05,
    )
    ids = {hit.chunk_id for hit in kept}
    assert canonical.chunk_id in ids
    assert guide.chunk_id in ids
    assert exception.chunk_id not in ids
