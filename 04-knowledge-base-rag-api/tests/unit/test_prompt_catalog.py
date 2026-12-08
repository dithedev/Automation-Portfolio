"""Verify that packaged prompts load and format without unresolved placeholders."""

import pytest

from app.texts.prompt_catalog import (
    COMPATIBILITY_EMBEDDING_INPUT,
    format_compatibility_prompt,
)


def test_compatibility_prompt_inserts_reasoning_effort() -> None:
    """Replace the effort placeholder while preserving the required output instruction."""
    prompt = format_compatibility_prompt("low")

    assert '"low"' in prompt
    assert '"ok"' in prompt
    assert "{reasoning_effort}" not in prompt


def test_compatibility_embedding_input_loads_from_package() -> None:
    """Load a non-empty embedding input from the packaged text resource."""
    assert COMPATIBILITY_EMBEDDING_INPUT
    assert COMPATIBILITY_EMBEDDING_INPUT.strip() == COMPATIBILITY_EMBEDDING_INPUT


def test_compatibility_prompt_rejects_empty_effort() -> None:
    """Reject an empty substitution that would make the smoke result ambiguous."""
    with pytest.raises(ValueError, match="must not be empty"):
        format_compatibility_prompt("")
