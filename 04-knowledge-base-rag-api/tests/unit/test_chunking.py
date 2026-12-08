"""Verify deterministic structure-aware parent and child chunking."""

from uuid import UUID

from app.ingestion.chunking import chunk_document
from app.ingestion.markdown import parse_markdown
from app.ingestion.models import (
    ChunkedDocument,
    ChunkingConfig,
    ChunkKind,
    StructureType,
)
from app.ingestion.tokenization import TiktokenTokenizer

GENERATION_ID = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
FINGERPRINT = "a" * 64
TOKENIZER = TiktokenTokenizer()


def _source(body: str) -> bytes:
    """Wrap a test body in valid production front matter."""
    return f"""---
document_id: chunk-fixture
title: Chunk fixture
language: en
version: '1.0'
status: active
effective_from: 2026-01-01T00:00:00Z
effective_to: null
updated_at: 2026-01-01T00:00:00Z
authority: canonical
topics: [chunking, tests]
supersedes: null
---
# Chunk fixture

{body}
""".encode()


def _chunk(
    body: str,
    config: ChunkingConfig | None = None,
) -> ChunkedDocument:
    """Parse and chunk a compact test document."""
    return chunk_document(
        parse_markdown(_source(body)),
        generation_id=GENERATION_ID,
        generation_fingerprint=FINGERPRINT,
        tokenizer=TOKENIZER,
        config=config,
    )


def test_creates_one_parent_per_section_and_links_children() -> None:
    """Connect ordered children while retaining section parents."""
    result = _chunk("First paragraph.\n\n## Details\n\nSecond paragraph.")

    assert len(result.parents) == 2
    assert all(parent.kind == ChunkKind.PARENT for parent in result.parents)
    assert result.children[0].previous_chunk_id is None
    assert result.children[0].next_chunk_id == result.children[1].id
    assert result.children[1].previous_chunk_id == result.children[0].id
    assert result.children[1].next_chunk_id is None
    assert result.children[0].section_id == result.parents[0].section_id
    assert result.children[1].section_id == result.parents[1].section_id


def test_ids_and_hashes_are_deterministic() -> None:
    """Produce stable identities for an unchanged generation."""
    first = _chunk("Stable paragraph.")
    second = _chunk("Stable paragraph.")

    assert first == second
    assert first.children[0].content_hash != first.children[0].embedding_hash


def test_section_ids_are_deterministic_and_generation_scoped() -> None:
    """Keep section links stable within a generation and distinct across generations."""
    document = parse_markdown(_source("Stable paragraph."))
    first = chunk_document(
        document,
        generation_id=GENERATION_ID,
        generation_fingerprint=FINGERPRINT,
        tokenizer=TOKENIZER,
    )
    second = chunk_document(
        document,
        generation_id=UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"),
        generation_fingerprint="b" * 64,
        tokenizer=TOKENIZER,
    )

    assert first.parents[0].section_id == first.children[0].section_id
    assert first.parents[0].section_id != second.parents[0].section_id


def test_source_text_always_matches_canonical_span() -> None:
    """Keep citation text independent from embedding context."""
    document = parse_markdown(_source("One.\n\nTwo.\n\nThree."))
    result = chunk_document(
        document,
        generation_id=GENERATION_ID,
        generation_fingerprint=FINGERPRINT,
        tokenizer=TOKENIZER,
    )

    for chunk in (
        *result.parents,
        *result.children,
    ):
        assert (
            document.canonical_text[chunk.source_span.start_offset : chunk.source_span.end_offset]
            == chunk.source_text
        )
        assert "Heading: Chunk fixture" in chunk.embedding_text


def test_splits_large_table_and_repeats_header_only_for_embedding() -> None:
    """Preserve rows and give every split group its columns."""
    rows = "\n".join(f"| Team {index} | {index * 100} |" for index in range(1, 15))
    body = f"| Plan | Limit |\n|---|---:|\n{rows}"
    result = _chunk(
        body,
        ChunkingConfig(
            target_tokens=35,
            soft_min_tokens=15,
            hard_max_tokens=50,
            overlap_tokens=5,
            parent_max_tokens=500,
        ),
    )

    assert len(result.children) > 1
    assert all(child.structure_type == StructureType.TABLE for child in result.children)
    assert all(child.token_count <= 50 for child in result.children)
    assert "Table columns:" in result.children[1].embedding_text
    assert result.children[1].source_text.startswith("| Team")


def test_splits_large_list_only_at_items_when_each_item_fits() -> None:
    """Avoid token cuts when natural list boundaries exist."""
    body = "\n".join(
        (f"- Item {index} has a distinct documented operational rule.") for index in range(1, 13)
    )
    result = _chunk(
        body,
        ChunkingConfig(
            target_tokens=35,
            soft_min_tokens=15,
            hard_max_tokens=50,
            overlap_tokens=5,
            parent_max_tokens=500,
        ),
    )

    assert len(result.children) > 1
    assert all(child.structure_type == StructureType.LIST for child in result.children)
    assert all(not child.used_fallback_split for child in result.children)
    assert all(child.source_text.lstrip().startswith("-") for child in result.children)


def test_marks_explicit_fallback_for_oversized_indivisible_block() -> None:
    """Keep limits when a paragraph has no structural cut."""
    result = _chunk(
        "x" * 2000,
        ChunkingConfig(
            target_tokens=30,
            soft_min_tokens=10,
            hard_max_tokens=40,
            overlap_tokens=5,
            parent_max_tokens=500,
        ),
    )

    assert len(result.children) > 1
    assert all(child.used_fallback_split for child in result.children)
    assert all(child.token_count <= 40 for child in result.children)


def test_retains_exception_and_link_relations() -> None:
    """Carry link relations; EN exception lexicon tagging stays off."""
    result = _chunk("Warning: except for [Enterprise](plans.md#enterprise), this rule applies.")

    child = result.children[0]

    assert child.is_exception is False
    assert child.relation_targets == ("plans.md#enterprise",)


def test_overlap_uses_only_previous_semantic_unit_and_stays_bounded() -> None:
    """Enrich a child without changing its citation span."""
    body = "\n\n".join(
        (f"Paragraph {index} contains a separate documented operational condition.")
        for index in range(1, 10)
    )
    result = _chunk(
        body,
        ChunkingConfig(
            target_tokens=30,
            soft_min_tokens=15,
            hard_max_tokens=55,
            overlap_tokens=12,
            parent_max_tokens=500,
        ),
    )

    assert len(result.children) > 1
    assert "Previous context:" in result.children[1].embedding_text
    assert "Previous context:\nParagraph " in result.children[1].embedding_text
    assert "Previous context:" not in result.children[1].source_text
    assert all(child.token_count <= 55 for child in result.children)


def test_overlap_never_starts_inside_a_sentence() -> None:
    """Keep only complete trailing sentences when a full unit is too large."""
    body = (
        "This deliberately long opening sentence "
        "contains several words that cannot fit "
        "inside the configured overlap budget. "
        "Complete context remains useful.\n\n"
        "A separate operational condition forces "
        "creation of the next retrieval chunk."
    )
    result = _chunk(
        body,
        ChunkingConfig(
            target_tokens=20,
            soft_min_tokens=10,
            hard_max_tokens=45,
            overlap_tokens=6,
            parent_max_tokens=500,
        ),
    )

    assert len(result.children) == 2
    assert (
        "Previous context:\nComplete context remains useful." in result.children[1].embedding_text
    )
    assert "overlap budget. Complete context" not in result.children[1].embedding_text
