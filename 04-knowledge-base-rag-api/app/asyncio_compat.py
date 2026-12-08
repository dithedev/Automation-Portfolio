"""Make asyncio compatible with async Psycopg on Windows."""

from __future__ import annotations

import asyncio
import sys


def configure_selector_event_loop_policy() -> None:
    """Prefer SelectorEventLoop on Windows so Psycopg async can connect.

    This helps entry points that honor the process event-loop policy. Uvicorn's
    default ``asyncio`` loop factory still forces ``ProactorEventLoop`` on
    Windows; use :func:`selector_loop_factory` with ``--loop`` for that path.
    """
    if sys.platform != "win32":
        return
    policy_cls = getattr(asyncio, "WindowsSelectorEventLoopPolicy", None)
    if policy_cls is None:
        return
    current = asyncio.get_event_loop_policy()
    if isinstance(current, policy_cls):
        return
    asyncio.set_event_loop_policy(policy_cls())


def selector_loop_factory() -> asyncio.AbstractEventLoop:
    """Create a SelectorEventLoop for ``uvicorn --loop`` (custom loop path).

    Uvicorn built-ins are ``factory(use_subprocess) -> loop_class``, but a custom
    ``--loop module:attr`` is imported and called with **zero** arguments by
    ``asyncio.Runner``. Returning the class itself makes ``loop.close()`` fail;
    return a concrete loop instance instead.
    """
    return asyncio.SelectorEventLoop()


configure_selector_event_loop_policy()
