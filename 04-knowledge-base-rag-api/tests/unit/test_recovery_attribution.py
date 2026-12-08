"""Neutral tests for recovery query priority and part-attributed recovery hits."""

from __future__ import annotations

from uuid import uuid4

from app.retrieval.models import RankedHit, ScoreType
from app.retrieval.multipart import attribute_hits, hit_part_ids
from app.retrieval.packing import fair_select_hits
from app.retrieval.recovery import (
    build_recovery_query_targets,
    lookup_gaps_for_empty_force_targets,
)
from app.services.evidence import canonicalize_assessment_to_s_labels
from app.services.evidence_schemas import (
    EvidenceAssessment,
    EvidenceLabel,
    EvidenceSupport,
    PartAssessment,
)
from app.services.retrieval import _normalize_extra_sparse_queries
from app.understanding.schemas import PartAnswerMode, QueryPart, SearchQuery


def _part(
    part_id: str,
    text: str,
    *,
    mode: PartAnswerMode = PartAnswerMode.VERIFY_PREMISE,
) -> QueryPart:
    """Build one neutral QueryPart with a single english search query."""
    return QueryPart(
        part_id=part_id,
        text=text,
        answer_mode=mode,
        search_queries=(SearchQuery(text=text, language="en", role="english"),),
    )


def _hit(*, score: float, start: int = 0) -> RankedHit:
    """Build one ranked hit for fair-select attribution tests."""
    return RankedHit(
        chunk_id=uuid4(),
        score=score,
        score_type=ScoreType.RRF,
        generation_id=uuid4(),
        document_id="doc-a",
        document_version="1.0",
        section_id=uuid4(),
        section_anchor="section",
        heading_path=("Section",),
        authority="canonical",
        content_hash="b" * 64,
        start_offset=start,
        end_offset=start + 10,
    )


def test_recovery_query_order_prefers_documented_lookup_gaps() -> None:
    """Lookup gaps fill recovery slots before earlier VP need_recovery parts."""
    parts = (
        _part("alpha", "alpha preference search"),
        _part("beta", "beta preference search"),
        _part(
            "gamma_lookup",
            "gamma documented fact search",
            mode=PartAnswerMode.DOCUMENTED_LOOKUP,
        ),
        _part(
            "delta_lookup",
            "delta documented fact search",
            mode=PartAnswerMode.DOCUMENTED_LOOKUP,
        ),
    )
    targets = build_recovery_query_targets(
        parts,
        lookup_gaps=("gamma_lookup", "delta_lookup"),
        need_recovery_part_ids=("alpha", "beta", "gamma_lookup"),
        recovery_queries=("assessor filler query",),
        max_queries=2,
    )
    assert targets == (
        ("gamma_lookup", "gamma documented fact search"),
        ("delta_lookup", "delta documented fact search"),
    )


def test_empty_force_targets_expand_only_when_force_recovery() -> None:
    """VP-only need_recovery must not expand empty targets to all parts."""
    parts = (
        _part("alpha", "alpha preference search"),
        _part(
            "price",
            "price documented fact search",
            mode=PartAnswerMode.DOCUMENTED_LOOKUP,
        ),
    )
    assert (
        lookup_gaps_for_empty_force_targets(
            parts,
            (),
            force_recovery=False,
            has_recovery_targets=False,
        )
        is None
    )
    assert lookup_gaps_for_empty_force_targets(
        parts,
        ("price",),
        force_recovery=True,
        has_recovery_targets=False,
    ) == ("price",)
    assert lookup_gaps_for_empty_force_targets(
        parts,
        (),
        force_recovery=True,
        has_recovery_targets=False,
    ) == ("alpha", "price")
    assert (
        lookup_gaps_for_empty_force_targets(
            parts,
            ("price",),
            force_recovery=True,
            has_recovery_targets=True,
        )
        is None
    )


def test_recovery_attribution_stamps_gap_part_id_not_recovery() -> None:
    """Normalized extras and attribute_hits use the targeted gap part_id."""
    normalized = _normalize_extra_sparse_queries(
        (("gamma_lookup", "gamma documented fact search"),)
    )
    assert normalized == (("gamma_lookup", "gamma documented fact search"),)
    attributed = attribute_hits(
        (_hit(score=0.8),),
        part_id=normalized[0][0],
        query_branch_id=f"{normalized[0][0]}:recovery",
    )
    assert hit_part_ids(attributed[0]) == ("gamma_lookup",)
    assert "recovery" not in hit_part_ids(attributed[0])


def test_plain_string_extras_still_normalize_to_recovery() -> None:
    """Legacy string-only extras remain attributed as recovery."""
    assert _normalize_extra_sparse_queries(("orphan recovery text",)) == (
        ("recovery", "orphan recovery text"),
    )


def test_fair_select_reserves_slot_for_gap_attributed_recovery_hit() -> None:
    """Hits stamped with a gap part_id occupy that part's reserved fused slot."""
    early = [
        attribute_hits((_hit(score=1.0 - index * 0.01, start=index * 10),), part_id="alpha")[0]
        for index in range(8)
    ]
    gap_recovery = attribute_hits(
        (_hit(score=0.4, start=900),),
        part_id="gamma_lookup",
        query_branch_id="gamma_lookup:recovery",
    )[0]
    selected = fair_select_hits(
        (*early, gap_recovery),
        part_ids=("alpha", "beta", "gamma_lookup"),
        fused_limit=3,
    )
    represented = {part for hit in selected for part in hit_part_ids(hit)}
    assert "gamma_lookup" in represented
    assert any(
        "gamma_lookup" in hit_part_ids(hit) and hit.chunk_id == gap_recovery.chunk_id
        for hit in selected
    )


def test_fair_select_prefers_recovery_hit_over_higher_primary_for_same_part() -> None:
    """Recovery-attributed hit wins the reserved slot against a stronger primary."""
    primary = attribute_hits(
        (_hit(score=0.95, start=0),),
        part_id="gamma_lookup",
        query_branch_id="gamma_lookup:hybrid",
    )[0]
    recovery = attribute_hits(
        (_hit(score=0.4, start=50),),
        part_id="gamma_lookup",
        query_branch_id="gamma_lookup:recovery",
    )[0]
    selected = fair_select_hits(
        (primary, recovery),
        part_ids=("gamma_lookup",),
        fused_limit=1,
    )
    assert len(selected) == 1
    assert selected[0].chunk_id == recovery.chunk_id


def test_vp_only_need_recovery_still_builds_targets() -> None:
    """Conversation-style VP recovery still fills slots when no lookup gaps exist."""
    parts = (
        _part("alpha", "alpha preference search"),
        _part("beta", "beta preference search"),
        _part("gamma", "gamma preference search"),
    )
    targets = build_recovery_query_targets(
        parts,
        lookup_gaps=(),
        need_recovery_part_ids=("alpha", "beta", "gamma"),
        recovery_queries=(),
        max_queries=2,
    )
    assert targets == (
        ("alpha", "alpha preference search"),
        ("beta", "beta preference search"),
    )


def test_canonicalize_assessment_maps_chunk_ids_to_s_labels() -> None:
    """Chunk-UUID selections from the assessor become citeable S-labels."""
    chunk_id = uuid4()
    labels = (
        EvidenceLabel(
            label="S3",
            chunk_id=chunk_id,
            generation_id=uuid4(),
            document_id="doc-a",
            document_version="1.0",
            section_anchor="section",
            start_offset=0,
            end_offset=10,
            content_hash="c" * 64,
            excerpt="neutral documented fact excerpt",
            url="https://example.test/doc",
        ),
    )
    assessment = EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="gamma_lookup",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=(str(chunk_id),),
                need_recovery=False,
            ),
        ),
    )
    rewritten = canonicalize_assessment_to_s_labels(assessment, labels)
    assert rewritten.parts[0].selected_evidence_ids == ("S3",)
