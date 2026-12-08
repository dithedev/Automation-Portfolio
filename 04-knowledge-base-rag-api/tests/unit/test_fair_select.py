"""Synthetic matrix for multi-part fair selection and provenance merging."""

from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from app.constants import MAX_QUERY_PARTS
from app.retrieval.models import RankedHit, ScoreType
from app.retrieval.multipart import attribute_hits, hit_part_ids
from app.retrieval.packing import dedupe_hits, fair_select_hits
from app.understanding.schemas import (
    PartAnswerMode,
    QueryAnalysis,
    QueryPart,
    SearchQuery,
    SourceMode,
)


def _hit(
    *,
    score: float,
    document_id: str = "doc-a",
    start: int = 0,
    chunk_id: UUID | None = None,
    authority: str = "canonical",
) -> RankedHit:
    """Build one ranked hit for fair-select tests."""
    return RankedHit(
        chunk_id=chunk_id or uuid4(),
        score=score,
        score_type=ScoreType.RRF,
        generation_id=uuid4(),
        document_id=document_id,
        document_version="1.0",
        section_id=uuid4(),
        section_anchor="section",
        heading_path=("Section",),
        authority=authority,
        content_hash="a" * 64,
        start_offset=start,
        end_offset=start + 10,
    )


def test_late_part_survives_fused_limit() -> None:
    """Coverage phase keeps a late part even when earlier parts have many hits."""
    early = [
        attribute_hits((_hit(score=1.0 - index * 0.01, start=index * 10),), part_id="p1")[0]
        for index in range(10)
    ]
    late = attribute_hits((_hit(score=0.5, document_id="doc-b", start=0),), part_id="p2")[0]
    selected = fair_select_hits(
        (*early, late),
        part_ids=("p1", "p2"),
        fused_limit=5,
    )
    represented = {part for hit in selected for part in hit_part_ids(hit)}
    assert "p1" in represented
    assert "p2" in represented
    assert len(selected) == 5


def test_shuffled_parts_same_semantic_result() -> None:
    """Part order must not change which parts are covered under the same limit."""
    hits = (
        *attribute_hits((_hit(score=0.9, start=0),), part_id="p1"),
        *attribute_hits((_hit(score=0.8, document_id="doc-b", start=0),), part_id="p2"),
        *attribute_hits((_hit(score=0.7, document_id="doc-c", start=0),), part_id="p3"),
    )
    first = fair_select_hits(hits, part_ids=("p1", "p2", "p3"), fused_limit=3)
    second = fair_select_hits(hits, part_ids=("p3", "p1", "p2"), fused_limit=3)
    assert {frozenset(hit_part_ids(hit)) for hit in first} == {
        frozenset(hit_part_ids(hit)) for hit in second
    }


def test_dual_attribution_after_dedupe() -> None:
    """One chunk found for two parts keeps both part ids after merge."""
    shared = _hit(score=0.9)
    first = attribute_hits((shared,), part_id="p1")[0]
    second = attribute_hits(
        (shared.model_copy(update={"score": 0.8}),),
        part_id="p2",
    )[0]
    merged = dedupe_hits((first, second))
    assert len(merged) == 1
    assert set(hit_part_ids(merged[0])) == {"p1", "p2"}
    assert merged[0].score == 0.9


def test_shared_candidate_one_slot_covers_two_parts() -> None:
    """Shared evidence occupies one fused slot while covering both parts."""
    shared = _hit(score=0.95)
    attributed = dedupe_hits(
        (
            attribute_hits((shared,), part_id="p1")[0],
            attribute_hits((shared.model_copy(update={"score": 0.9}),), part_id="p2")[0],
        )
    )
    selected = fair_select_hits(attributed, part_ids=("p1", "p2"), fused_limit=1)
    assert len(selected) == 1
    assert set(hit_part_ids(selected[0])) == {"p1", "p2"}


def test_empty_part_gets_no_fictional_evidence() -> None:
    """Parts without hits do not consume coverage slots."""
    only_p1 = attribute_hits((_hit(score=0.9),), part_id="p1")
    selected = fair_select_hits(only_p1, part_ids=("p1", "p2"), fused_limit=3)
    assert all("p2" not in hit_part_ids(hit) for hit in selected)
    assert any("p1" in hit_part_ids(hit) for hit in selected)


def test_query_branch_count_does_not_bias_parts() -> None:
    """Repeating the same part attribution must not displace another part."""
    p1_a = attribute_hits(
        (_hit(score=0.6, start=0),),
        part_id="p1",
        query_branch_id="p1:a",
    )[0]
    p1_b = attribute_hits(
        (_hit(score=0.59, start=10),),
        part_id="p1",
        query_branch_id="p1:b",
    )[0]
    p1_c = attribute_hits(
        (_hit(score=0.58, start=20),),
        part_id="p1",
        query_branch_id="p1:c",
    )[0]
    p2 = attribute_hits((_hit(score=0.5, document_id="doc-b"),), part_id="p2")[0]
    selected = fair_select_hits(
        (p1_a, p1_b, p1_c, p2),
        part_ids=("p1", "p2"),
        fused_limit=2,
    )
    represented = {part for hit in selected for part in hit_part_ids(hit)}
    assert represented == {"p1", "p2"}


def test_branch_permutation_stable() -> None:
    """Reordering attributed hits keeps the same selected chunk set."""
    hits = (
        attribute_hits((_hit(score=0.9, start=0),), part_id="p1")[0],
        attribute_hits((_hit(score=0.8, document_id="doc-b"),), part_id="p2")[0],
        attribute_hits((_hit(score=0.4, document_id="doc-c"),), part_id="p1")[0],
    )
    forward = fair_select_hits(hits, part_ids=("p1", "p2"), fused_limit=2)
    reverse = fair_select_hits(tuple(reversed(hits)), part_ids=("p1", "p2"), fused_limit=2)
    assert {hit.chunk_id for hit in forward} == {hit.chunk_id for hit in reverse}


def test_global_fill_does_not_drop_coverage() -> None:
    """Fill may add extras but must retain at least one hit per covered part."""
    coverage = (
        attribute_hits((_hit(score=0.5, start=0),), part_id="p1")[0],
        attribute_hits((_hit(score=0.4, document_id="doc-b"),), part_id="p2")[0],
    )
    filler = attribute_hits(
        (_hit(score=0.99, document_id="doc-c"),),
        part_id="p1",
    )[0]
    selected = fair_select_hits(
        (*coverage, filler),
        part_ids=("p1", "p2"),
        fused_limit=3,
    )
    represented = {part for hit in selected for part in hit_part_ids(hit)}
    assert "p1" in represented and "p2" in represented
    assert len(selected) == 3


def test_fused_limit_equals_and_less_than_parts() -> None:
    """Equal limit covers all parts; smaller limit covers as many as slots allow."""
    hits = tuple(
        attribute_hits(
            (_hit(score=0.9 - index * 0.1, document_id=f"doc-{index}"),),
            part_id=f"p{index}",
        )[0]
        for index in range(1, 5)
    )
    equal = fair_select_hits(hits, part_ids=("p1", "p2", "p3", "p4"), fused_limit=4)
    assert len(equal) == 4
    short = fair_select_hits(hits, part_ids=("p1", "p2", "p3", "p4"), fused_limit=2)
    assert len(short) == 2
    assert {next(iter(hit_part_ids(hit))) for hit in short} == {"p1", "p2"}


def test_deterministic_tie_break() -> None:
    """Equal scores resolve by authority then source position."""
    left = attribute_hits(
        (_hit(score=0.5, document_id="doc-a", start=10, authority="guide"),),
        part_id="p1",
    )[0]
    right = attribute_hits(
        (_hit(score=0.5, document_id="doc-a", start=0, authority="canonical"),),
        part_id="p1",
    )[0]
    selected = fair_select_hits((left, right), part_ids=("p1",), fused_limit=1)
    assert selected[0].start_offset == 0
    assert selected[0].authority == "canonical"


def test_seventh_part_rejected_by_schema() -> None:
    """Provider output beyond MAX_QUERY_PARTS is invalid, not silently truncated."""
    parts = tuple(
        QueryPart(
            part_id=f"p{index}",
            text=f"part {index}",
            answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
            search_queries=(SearchQuery(role="english", text=f"query {index}", language="en"),),
        )
        for index in range(1, MAX_QUERY_PARTS + 2)
    )
    with pytest.raises(ValidationError):
        QueryAnalysis(
            resolved_question="too many parts",
            detected_language="en",
            answer_language="en",
            source_mode=SourceMode.KNOWLEDGE,
            goals=("explain",),
            parts=parts,
        )


def test_price_part_starves_when_price_bearing_not_attributed() -> None:
    """Price part starves when price-bearing hits are not attributed to it.

    fair_select cannot surface price text for a part that only has intro hits
    attributed, even when price-bearing chunks exist for other parts. Documents
    pack starvation under mis-attribution; ownership stays with attribution /
    multipart fusion, not recovery query preference.
    """
    intro = attribute_hits(
        (_hit(score=0.99, document_id="plans-overview", start=0),),
        part_id="price",
    )[0]
    price_bearing = attribute_hits(
        (_hit(score=0.95, document_id="plan-table", start=0),),
        part_id="other",
    )[0]
    also_price = attribute_hits(
        (_hit(score=0.94, document_id="prices-and-payment-timing", start=10),),
        part_id="other",
    )[0]
    selected = fair_select_hits(
        (intro, price_bearing, also_price),
        part_ids=("price", "other"),
        fused_limit=2,
    )
    by_doc = {hit.document_id for hit in selected}
    # Coverage gives price→intro and other→best price-bearing; intro occupies the
    # price slot so the pack for `price` lacks plan-table / prices anchors.
    assert "plans-overview" in by_doc
    price_slot = next(hit for hit in selected if "price" in hit_part_ids(hit))
    assert price_slot.document_id == "plans-overview"
    assert price_slot.document_id not in {"plan-table", "prices-and-payment-timing"}


def test_price_part_keeps_price_bearing_when_attributed() -> None:
    """Control: when price-bearing is attributed to the price part, fair_select keeps it."""
    intro = attribute_hits(
        (_hit(score=0.99, document_id="plans-overview", start=0),),
        part_id="price",
    )[0]
    price_bearing = attribute_hits(
        (_hit(score=0.50, document_id="plan-table", start=0),),
        part_id="price",
    )[0]
    selected = fair_select_hits(
        (intro, price_bearing),
        part_ids=("price",),
        fused_limit=1,
    )
    # Per-part coverage picks the best single hit for `price` (higher score = intro).
    # With fused_limit=1 the intro wins - proving score-within-part, not cross-part
    # rescue. A second slot would still need attribution to include plan-table.
    assert len(selected) == 1
    assert selected[0].document_id == "plans-overview"

    selected_two = fair_select_hits(
        (intro, price_bearing),
        part_ids=("price",),
        fused_limit=2,
    )
    docs = {hit.document_id for hit in selected_two}
    assert "plans-overview" in docs
    assert "plan-table" in docs
