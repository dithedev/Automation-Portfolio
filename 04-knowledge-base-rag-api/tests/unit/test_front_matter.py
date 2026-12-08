"""Verify strict and safe source metadata parsing."""

import pytest

from app.ingestion.errors import CorpusValidationError
from app.ingestion.front_matter import decode_source, parse_front_matter

VALID = b"""---
document_id: sample-doc
title: Sample
language: en
version: '1.0'
status: active
effective_from: 2026-01-01T00:00:00Z
effective_to: null
updated_at: 2026-01-01T00:00:00Z
authority: canonical
topics: [billing, limits]
supersedes: null
---
# Sample

Body.
"""


def test_parses_complete_front_matter_and_preserves_body_offset() -> None:
    """Return typed metadata while keeping the original source untouched."""
    text = decode_source(VALID)
    metadata, body_start = parse_front_matter(text)

    assert metadata.document_id == "sample-doc"
    assert metadata.version == "1.0"
    assert metadata.topics == ("billing", "limits")
    assert text[body_start:] == "# Sample\n\nBody.\n"


@pytest.mark.parametrize(
    "source",
    [
        VALID.replace(
            b"title: Sample\n",
            b"title: Sample\ntitle: Hidden\n",
        ),
        VALID.replace(b"language: en\n", b""),
        VALID.replace(
            b"authority: canonical",
            b"authority: unknown",
        ),
        VALID.replace(
            b"effective_to: null",
            b"effective_to: 2025-01-01T00:00:00Z",
        ),
        VALID.replace(
            b"updated_at: 2026-01-01T00:00:00Z",
            b"updated_at: 2026-01-01T03:00:00+03:00",
        ),
    ],
)
def test_rejects_invalid_or_ambiguous_metadata(
    source: bytes,
) -> None:
    """Fail closed for duplicate, incomplete, or non-UTC metadata."""
    with pytest.raises(CorpusValidationError):
        parse_front_matter(decode_source(source))


def test_rejects_invalid_utf8_and_nul() -> None:
    """Reject bytes that cannot have trustworthy character offsets."""
    with pytest.raises(CorpusValidationError):
        decode_source(b"\xff")

    with pytest.raises(CorpusValidationError):
        decode_source(VALID + b"\x00")
