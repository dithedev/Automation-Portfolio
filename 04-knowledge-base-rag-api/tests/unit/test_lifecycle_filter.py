"""Lifecycle validity filtering for future and archived sources."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from app.retrieval.lifecycle import (
    document_active_at,
    filter_hits_by_lifecycle,
    is_effective_at,
)
from app.retrieval.models import RankedHit, ScoreType


def _hit(
    *,
    effective_from: datetime | None,
    effective_to: datetime | None = None,
) -> RankedHit:
    """Build one ranked hit with optional lifecycle metadata."""
    return RankedHit(
        chunk_id=uuid4(),
        score=1.0,
        score_type=ScoreType.DENSE,
        generation_id=uuid4(),
        document_id="doc",
        document_version="1.0",
        section_id=uuid4(),
        section_anchor="a",
        authority="canonical",
        content_hash="a" * 64,
        start_offset=0,
        end_offset=10,
        effective_from=effective_from,
        effective_to=effective_to,
    )


def test_half_open_effective_window() -> None:
    """Include as_of on effective_from; exclude as_of on effective_to."""
    start = datetime(2026, 1, 1, tzinfo=UTC)
    end = datetime(2026, 6, 1, tzinfo=UTC)
    assert is_effective_at(start, end, start) is True
    assert is_effective_at(start, end, datetime(2026, 5, 31, tzinfo=UTC)) is True
    assert is_effective_at(start, end, end) is False
    assert is_effective_at(start, None, datetime(2026, 12, 1, tzinfo=UTC)) is True


def test_filter_hits_excludes_future_and_expired() -> None:
    """Future and expired hits drop out; current hits remain."""
    as_of = datetime(2026, 11, 10, tzinfo=UTC)
    current = _hit(effective_from=datetime(2026, 1, 1, tzinfo=UTC))
    future = _hit(effective_from=datetime(2026, 12, 1, tzinfo=UTC))
    expired = _hit(
        effective_from=datetime(2026, 1, 1, tzinfo=UTC),
        effective_to=datetime(2026, 9, 1, tzinfo=UTC),
    )
    kept = filter_hits_by_lifecycle((current, future, expired), as_of)
    assert kept == (current,)


def test_archived_status_not_active_even_inside_window() -> None:
    """Only active documents contribute evidence."""
    as_of = datetime(2026, 8, 1, tzinfo=UTC)
    start = datetime(2026, 7, 1, tzinfo=UTC)
    end = datetime(2026, 9, 1, tzinfo=UTC)
    assert (
        document_active_at(
            status="archived",
            effective_from=start,
            effective_to=end,
            as_of=as_of,
        )
        is False
    )
    assert (
        document_active_at(
            status="active",
            effective_from=start,
            effective_to=end,
            as_of=as_of,
        )
        is True
    )
