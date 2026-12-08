"""Configure event loops used by all asynchronous PostgreSQL tests."""

import asyncio
import os
from collections.abc import Callable

import pytest


def pytest_configure(config: pytest.Config) -> None:
    """Ensure Settings can load without a paid key; stubs avoid network calls."""
    del config
    if not os.environ.get("OPENAI_API_KEY", "").strip():
        os.environ["OPENAI_API_KEY"] = "sk-test-not-a-real-key"


def pytest_asyncio_loop_factories(
    config: pytest.Config,
    item: pytest.Item,
) -> dict[str, Callable[[], asyncio.AbstractEventLoop]]:
    """Use a selector-based loop supported by asynchronous Psycopg on Windows."""
    del config, item

    return {
        "selector": asyncio.SelectorEventLoop,
    }
