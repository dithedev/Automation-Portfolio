"""Filter retrieval candidates by canonical effective windows."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from app.retrieval.models import RankedHit


def utc_now() -> datetime:
    """Return the current UTC instant used as default ask-time as_of."""
    return datetime.now(UTC)


def is_effective_at(
    effective_from: datetime,
    effective_to: datetime | None,
    as_of: datetime,
) -> bool:
    """Return whether a half-open effective interval covers as_of.

    Interval semantics match ingest validation: effective_from <= as_of and
    (effective_to is None or as_of < effective_to).
    """
    point = as_of if as_of.tzinfo is not None else as_of.replace(tzinfo=UTC)
    start = (
        effective_from if effective_from.tzinfo is not None else effective_from.replace(tzinfo=UTC)
    )
    if point < start:
        return False
    if effective_to is None:
        return True
    end = effective_to if effective_to.tzinfo is not None else effective_to.replace(tzinfo=UTC)
    return point < end


def filter_hits_by_lifecycle(
    hits: Sequence[RankedHit],
    as_of: datetime,
) -> tuple[RankedHit, ...]:
    """Drop hits whose payload effective window does not cover as_of.

    Hits without lifecycle metadata are retained so legacy/test points that omit
    dates are not silently discarded; production index payloads always set them.
    """
    kept: list[RankedHit] = []
    for hit in hits:
        if hit.effective_from is None:
            kept.append(hit)
            continue
        if is_effective_at(hit.effective_from, hit.effective_to, as_of):
            kept.append(hit)
    return tuple(kept)


def document_active_at(
    *,
    status: str,
    effective_from: datetime,
    effective_to: datetime | None,
    as_of: datetime,
) -> bool:
    """Return whether a retained document may contribute evidence at as_of."""
    if status != "active":
        return False
    return is_effective_at(effective_from, effective_to, as_of)
