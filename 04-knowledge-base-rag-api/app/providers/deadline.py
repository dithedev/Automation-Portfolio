"""Share a request-scoped deadline clock across provider adapters."""

from __future__ import annotations

from contextvars import ContextVar

from app.providers.retry import DeadlineClock, DeadlineExceededError
from app.texts.api import ERROR_DEADLINE_EXHAUSTED

_deadline_clock: ContextVar[DeadlineClock | None] = ContextVar(
    "rag_deadline_clock",
    default=None,
)


def set_deadline_clock(clock: DeadlineClock | None) -> None:
    """Bind or clear the deadline clock for the current task."""
    _deadline_clock.set(clock)


def get_deadline_clock() -> DeadlineClock | None:
    """Return the active deadline clock when one is bound."""
    return _deadline_clock.get()


def ensure_deadline() -> None:
    """Raise when a bound request clock has no remaining budget.

    No-op when no clock is bound (CLI/tests without an HTTP deadline).
    Does not skip work: callers use this only to refuse starting the next
    stage after the shared budget is already exhausted.
    """
    clock = get_deadline_clock()
    if clock is not None and clock.expired():
        raise DeadlineExceededError(ERROR_DEADLINE_EXHAUSTED)
