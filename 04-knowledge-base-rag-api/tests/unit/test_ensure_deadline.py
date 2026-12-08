"""Unit tests for shared orchestration deadline budgeting helper."""

import pytest

from app.providers.deadline import ensure_deadline, set_deadline_clock
from app.providers.retry import DeadlineClock, DeadlineExceededError


def test_ensure_deadline_noop_without_bound_clock() -> None:
    """No HTTP deadline clock means orchestration must not invent a failure."""
    set_deadline_clock(None)
    ensure_deadline()


def test_ensure_deadline_allows_stage_when_budget_remains() -> None:
    """Non-expired clock permits the next stage to start."""
    ticks = {"t": 0.0}
    clock = DeadlineClock(deadline_seconds=10.0, _now=lambda: ticks["t"])
    clock.start()
    ticks["t"] = 3.0
    set_deadline_clock(clock)
    try:
        ensure_deadline()
        assert clock.remaining() == 7.0
    finally:
        set_deadline_clock(None)


def test_ensure_deadline_blocks_next_stage_when_expired() -> None:
    """Expired shared clock refuses starting further orchestration work."""
    ticks = {"t": 0.0}
    clock = DeadlineClock(deadline_seconds=1.0, _now=lambda: ticks["t"])
    clock.start()
    ticks["t"] = 2.0
    set_deadline_clock(clock)
    try:
        with pytest.raises(DeadlineExceededError):
            ensure_deadline()
    finally:
        set_deadline_clock(None)
