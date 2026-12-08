"""Verify AST structures and exact source maps used by later chunking."""

from app.ingestion.markdown import parse_markdown
from app.ingestion.models import StructureType

SOURCE = """---
document_id: parser-fixture
title: Parser fixture
language: en
version: '1.0'
status: active
effective_from: 2026-01-01T00:00:00Z
effective_to: null
updated_at: 2026-01-01T00:00:00Z
authority: canonical
topics: [parser]
supersedes: null
---
# Parser fixture

Intro with [safe](guide.md#details) and [unsafe](javascript:alert).

## Details

| Plan | Limit |
|---|---:|
| Team | 1,000 |

- First item
- Second item

> Warning: an exception stays attached.

```json
{"value": "žąsis"}
```

## Details

Final paragraph.
"""


def test_builds_sections_paths_duplicate_anchors_and_structure_blocks() -> None:
    """Preserve hierarchy while representing every container once."""
    document = parse_markdown(SOURCE.encode())

    assert [section.anchor for section in document.sections] == [
        "parser-fixture",
        "details",
        "details-1",
    ]

    assert document.sections[1].heading_path == (
        "Parser fixture",
        "Details",
    )

    assert [block.structure_type for block in document.sections[1].blocks] == [
        StructureType.TABLE,
        StructureType.LIST,
        StructureType.BLOCKQUOTE,
        StructureType.CODE,
    ]

    assert document.sections[1].blocks[2].is_exception is False


def test_every_block_span_reconstructs_exact_canonical_text() -> None:
    """Make citations reconstructible without enriched embedding text."""
    document = parse_markdown(SOURCE.encode())

    for section in document.sections:
        reconstructed = document.canonical_text[section.span.start_offset : section.span.end_offset]
        assert reconstructed.startswith("#") or reconstructed.startswith(section.heading)
        assert section.heading in reconstructed or reconstructed.startswith(
            "#" * section.heading_level
        )

        for block in section.blocks:
            assert (
                document.canonical_text[block.span.start_offset : block.span.end_offset]
                == block.text
            )


def test_classifies_links_without_executing_targets() -> None:
    """Retain safe-target metadata for later rendering and validation."""
    document = parse_markdown(SOURCE.encode())
    links = document.sections[0].blocks[0].links

    assert [
        (
            link.target,
            link.safe,
            link.external,
        )
        for link in links
    ] == [
        ("guide.md#details", True, False),
        ("javascript:alert", False, False),
    ]
