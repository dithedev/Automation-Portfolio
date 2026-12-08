"""Verify corpus-wide chunk quality gates and manual-review selection."""

from pathlib import Path

from app.ingestion.models import ChunkingConfig
from app.ingestion.quality import analyze_corpus
from app.ingestion.tokenization import TiktokenTokenizer

TOKENIZER = TiktokenTokenizer()


def _document(document_id: str, body: str) -> str:
    """Build one complete test source using the production metadata schema."""
    return f"""---
document_id: {document_id}
title: {document_id}
language: en
version: '1.0'
status: active
effective_from: 2026-01-01T00:00:00Z
effective_to: null
updated_at: 2026-01-01T00:00:00Z
authority: canonical
topics: [quality]
supersedes: null
---
# {document_id}

{body}
"""


def test_reports_full_block_coverage_and_deterministic_review(
    tmp_path: Path,
) -> None:
    """Require complete coverage and stable mandatory-plus-sample selection."""
    main = tmp_path / "main"
    fixtures = tmp_path / "fixtures"
    main.mkdir()
    fixtures.mkdir()

    paragraphs = "\n\n".join(
        (f"Paragraph {index} documents a separate operational condition for testing.")
        for index in range(60)
    )

    (main / "guide.md").write_text(
        _document(
            "guide",
            (
                "| Plan | Limit |\n"
                "|---|---:|\n"
                "| Team | 100 |\n\n"
                "Warning: an exception applies.\n\n"
                f"{paragraphs}"
            ),
        ),
        encoding="utf-8",
    )
    (fixtures / "fixture.md").write_text(
        _document(
            "fixture",
            "A fixture paragraph.",
        ),
        encoding="utf-8",
    )

    config = ChunkingConfig(
        target_tokens=30,
        soft_min_tokens=10,
        hard_max_tokens=60,
        overlap_tokens=5,
        parent_max_tokens=500,
    )

    first = analyze_corpus(
        main,
        fixture_root=fixtures,
        tokenizer=TOKENIZER,
        config=config,
        minimum_review_size=25,
    )
    second = analyze_corpus(
        main,
        fixture_root=fixtures,
        tokenizer=TOKENIZER,
        config=config,
        minimum_review_size=25,
    )

    assert first == second
    assert first.report.status == "passed"
    assert first.report.coverage_ratio == 1.0
    assert first.report.fatal_count == 0
    assert first.review.selected >= 25
    assert any(
        item.mandatory_reason and "table" in item.mandatory_reason for item in first.review.items
    )
    assert any(
        item.mandatory_reason and "exception" in item.mandatory_reason
        for item in first.review.items
    )


def test_broken_link_is_warning_not_silent(
    tmp_path: Path,
) -> None:
    """Expose unresolved source relations with their affected source span."""
    main = tmp_path / "main"
    main.mkdir()

    (main / "guide.md").write_text(
        _document(
            "guide",
            "See [missing](missing.md#unknown).",
        ),
        encoding="utf-8",
    )

    bundle = analyze_corpus(
        main,
        fixture_root=None,
        tokenizer=TOKENIZER,
        minimum_review_size=1,
    )

    broken = [issue for issue in bundle.report.issues if issue.code == "broken_internal_link"]

    assert bundle.report.status == "passed"
    assert len(broken) == 1
    assert broken[0].span is not None


def test_table_header_check_accepts_crlf_source(
    tmp_path: Path,
) -> None:
    """Treat Windows line endings as equivalent in structural checks only."""
    main = tmp_path / "main"
    main.mkdir()

    source = _document(
        "guide",
        ("| Plan | Limit |\n|---|---:|\n| Team | 100 |\n| Pro | 500 |"),
    )
    (main / "guide.md").write_bytes(source.replace("\n", "\r\n").encode("utf-8"))

    bundle = analyze_corpus(
        main,
        fixture_root=None,
        tokenizer=TOKENIZER,
        config=ChunkingConfig(
            target_tokens=30,
            soft_min_tokens=10,
            hard_max_tokens=60,
            overlap_tokens=5,
            parent_max_tokens=500,
        ),
        minimum_review_size=1,
    )

    assert bundle.report.status == "passed"
    assert bundle.report.coverage_ratio == 1.0
    assert bundle.report.fatal_count == 0
