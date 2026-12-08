"""Measure parser and chunk quality without provider or database calls."""

import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field

from app.ingestion.chunking import chunk_document
from app.ingestion.errors import CorpusValidationError
from app.ingestion.front_matter import load_source
from app.ingestion.markdown import parse_markdown
from app.ingestion.models import (
    ChunkDraft,
    ChunkedDocument,
    ChunkingConfig,
    MarkdownBlock,
    ParsedDocument,
    SourceSpan,
    StructureType,
)
from app.ingestion.tokenization import Tokenizer
from app.texts.ingestion import (
    CORPUS_EMPTY,
    CORPUS_INPUT_TOO_LARGE,
    CORPUS_SYMLINK,
    CORPUS_TOO_MANY_DOCUMENTS,
    QUALITY_BROKEN_INTERNAL_LINK,
    QUALITY_DUPLICATE_CHUNK_ID,
    QUALITY_FALLBACK_TOKEN_SPLIT,
    QUALITY_HARD_MAX_EXCEEDED,
    QUALITY_LARGE_PARENT,
    QUALITY_LOST_MEANINGFUL_BLOCK,
    QUALITY_ORPHAN_FOOTNOTE,
    QUALITY_SHORT_CHUNK,
    QUALITY_SOURCE_SPAN_MISMATCH,
    QUALITY_TABLE_HEADER_LOST,
    REVIEW_CONFIRM_EMBEDDING_TEXT,
    REVIEW_CONFIRM_SOURCE_TEXT,
    REVIEW_CONFIRM_STATUS,
    REVIEW_CONFIRM_STRUCTURE,
)

MAX_CORPUS_DOCUMENTS = 100
MAX_CORPUS_BYTES = 20 * 1024 * 1024
_REPORT_NAMESPACE = UUID("206b293f-1152-58e5-b980-1e48cd5c7bb6")
_INTERNAL_LINK = re.compile(r"^(?![a-z][a-z0-9+.-]*:)([^#]*)(?:#(.*))?$", re.IGNORECASE)
_FOOTNOTE_REFERENCE = re.compile(r"\[\^([^\]]+)]")
_FOOTNOTE_DEFINITION = re.compile(r"(?m)^\[\^([^\]]+)]:")


class QualityRecord(BaseModel):
    """Reject report drift and keep generated quality data immutable."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class QualityIssue(QualityRecord):
    """Locate one fatal or warning condition in retained source text."""

    severity: str
    code: str
    message: str
    source_path: str
    document_id: str
    section_anchor: str | None = None
    chunk_id: UUID | None = None
    span: SourceSpan | None = None


class TokenPercentiles(QualityRecord):
    """Summarize child retrieval sizes with deterministic nearest ranks."""

    minimum: int = Field(ge=0)
    p50: int = Field(ge=0)
    p90: int = Field(ge=0)
    p95: int = Field(ge=0)
    p99: int = Field(ge=0)
    maximum: int = Field(ge=0)


class QualityReport(QualityRecord):
    """Describe structural coverage and chunk quality for main and fixture sources."""

    status: str
    fingerprint: str
    main_documents: int = Field(ge=0)
    fixture_documents: int = Field(ge=0)
    sections: int = Field(ge=0)
    meaningful_blocks: int = Field(ge=0)
    covered_blocks: int = Field(ge=0)
    coverage_ratio: float = Field(ge=0.0, le=1.0)
    parent_chunks: int = Field(ge=0)
    child_chunks: int = Field(ge=0)
    token_percentiles: TokenPercentiles
    block_structure_distribution: dict[str, int]
    chunk_structure_distribution: dict[str, int]
    duplicate_chunks: int = Field(ge=0)
    duplicate_ratio: float = Field(ge=0.0, le=1.0)
    fallback_splits: int = Field(ge=0)
    fatal_count: int = Field(ge=0)
    warning_count: int = Field(ge=0)
    issues: tuple[QualityIssue, ...]


class ReviewItem(QualityRecord):
    """Expose exact source and embedding projections for manual inspection."""

    review_status: str = "pending"
    chunk_id: UUID
    source_path: str
    document_id: str
    section_anchor: str
    structure_type: StructureType
    source_start_line: int
    source_end_line: int
    token_count: int
    is_exception: bool
    used_fallback_split: bool
    mandatory_reason: str | None
    source_text: str
    embedding_text: str


class ReviewManifest(QualityRecord):
    """List mandatory and deterministic sample chunks for human approval."""

    fingerprint: str
    minimum_required: int = Field(ge=1)
    selected: int = Field(ge=0)
    instructions: tuple[str, ...]
    items: tuple[ReviewItem, ...]


class QualityBundle(QualityRecord):
    """Return the machine gate and human-review manifest together."""

    report: QualityReport
    review: ReviewManifest


def _discover(root: Path) -> list[Path]:
    """Find regular Markdown files below a configured safe root."""
    resolved_root = root.resolve()
    if not resolved_root.is_dir():
        raise CorpusValidationError(CORPUS_EMPTY)

    paths = sorted(path for path in resolved_root.rglob("*.md") if path.is_file())
    if not paths:
        raise CorpusValidationError(CORPUS_EMPTY)
    if len(paths) > MAX_CORPUS_DOCUMENTS:
        raise CorpusValidationError(CORPUS_TOO_MANY_DOCUMENTS)
    if any(path.is_symlink() for path in paths):
        raise CorpusValidationError(CORPUS_SYMLINK)
    if sum(path.stat().st_size for path in paths) > MAX_CORPUS_BYTES:
        raise CorpusValidationError(CORPUS_INPUT_TOO_LARGE)

    return paths


def _fingerprint(
    paths: list[tuple[str, Path]],
    config: ChunkingConfig,
) -> str:
    """Hash ordered paths, exact bytes, and chunking configuration."""
    digest = hashlib.sha256()
    digest.update(json.dumps(config.model_dump(), sort_keys=True).encode())

    for label, path in paths:
        digest.update(label.encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")

    return digest.hexdigest()


def _nearest_rank(values: list[int], percentile: float) -> int:
    """Return a deterministic nearest-rank percentile or zero for no values."""
    if not values:
        return 0

    ordered = sorted(values)
    index = max(0, math.ceil(percentile * len(ordered)) - 1)
    return ordered[index]


def _percentiles(values: list[int]) -> TokenPercentiles:
    """Build the token distribution required by the ingestion report."""
    if not values:
        return TokenPercentiles(
            minimum=0,
            p50=0,
            p90=0,
            p95=0,
            p99=0,
            maximum=0,
        )

    return TokenPercentiles(
        minimum=min(values),
        p50=_nearest_rank(values, 0.50),
        p90=_nearest_rank(values, 0.90),
        p95=_nearest_rank(values, 0.95),
        p99=_nearest_rank(values, 0.99),
        maximum=max(values),
    )


def _block_covered(
    block: MarkdownBlock,
    children: tuple[ChunkDraft, ...],
) -> bool:
    """Require child source intervals to cover a meaningful block without gaps."""
    intervals = sorted(
        (
            max(block.span.start_offset, chunk.source_span.start_offset),
            min(block.span.end_offset, chunk.source_span.end_offset),
        )
        for chunk in children
        if chunk.source_span.start_offset < block.span.end_offset
        and chunk.source_span.end_offset > block.span.start_offset
    )

    cursor = block.span.start_offset

    for start, end in intervals:
        if start > cursor:
            return False

        cursor = max(cursor, end)

        if cursor >= block.span.end_offset:
            return True

    return False


def _normalize_newlines(text: str) -> str:
    """Normalize line endings only for platform-independent comparisons."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _issue(
    severity: str,
    code: str,
    message: str,
    source_path: str,
    document: ParsedDocument,
    *,
    section_anchor: str | None = None,
    chunk: ChunkDraft | None = None,
    span: SourceSpan | None = None,
) -> QualityIssue:
    """Build a consistently scoped quality issue."""
    return QualityIssue(
        severity=severity,
        code=code,
        message=message,
        source_path=source_path,
        document_id=document.front_matter.document_id,
        section_anchor=section_anchor,
        chunk_id=chunk.id if chunk else None,
        span=span or (chunk.source_span if chunk else None),
    )


def _document_issues(
    source_path: str,
    document: ParsedDocument,
    chunks: ChunkedDocument,
    config: ChunkingConfig,
    known_documents: dict[str, set[str]],
) -> tuple[list[QualityIssue], int]:
    """Check coverage, sizes, links, footnotes, tables, and exact source spans."""
    issues: list[QualityIssue] = []
    covered = 0
    children_by_section: dict[str, tuple[ChunkDraft, ...]] = {}

    for section in document.sections:
        section_children = tuple(
            chunk for chunk in chunks.children if chunk.section_anchor == section.anchor
        )
        children_by_section[section.anchor] = section_children

        for block in section.blocks:
            if _block_covered(block, section_children):
                covered += 1
            else:
                issues.append(
                    _issue(
                        "fatal",
                        "lost_meaningful_block",
                        QUALITY_LOST_MEANINGFUL_BLOCK,
                        source_path,
                        document,
                        section_anchor=section.anchor,
                        span=block.span,
                    )
                )

            if block.structure_type == StructureType.TABLE:
                header = "\n".join(_normalize_newlines(block.text).splitlines()[:2])
                table_chunks = tuple(
                    chunk
                    for chunk in section_children
                    if chunk.source_span.start_offset < block.span.end_offset
                    and chunk.source_span.end_offset > block.span.start_offset
                )

                for chunk in table_chunks:
                    source_text = _normalize_newlines(chunk.source_text)
                    embedding_text = _normalize_newlines(chunk.embedding_text)

                    if header not in source_text and header not in embedding_text:
                        issues.append(
                            _issue(
                                "fatal",
                                "table_header_lost",
                                QUALITY_TABLE_HEADER_LOST,
                                source_path,
                                document,
                                section_anchor=section.anchor,
                                chunk=chunk,
                            )
                        )

    for chunk in chunks.children:
        exact = document.canonical_text[
            chunk.source_span.start_offset : chunk.source_span.end_offset
        ]

        if exact != chunk.source_text:
            issues.append(
                _issue(
                    "fatal",
                    "source_span_mismatch",
                    QUALITY_SOURCE_SPAN_MISMATCH,
                    source_path,
                    document,
                    section_anchor=chunk.section_anchor,
                    chunk=chunk,
                )
            )

        if chunk.token_count > config.hard_max_tokens:
            issues.append(
                _issue(
                    "fatal",
                    "hard_max_exceeded",
                    QUALITY_HARD_MAX_EXCEEDED,
                    source_path,
                    document,
                    section_anchor=chunk.section_anchor,
                    chunk=chunk,
                )
            )
        elif chunk.token_count < config.soft_min_tokens:
            issues.append(
                _issue(
                    "warning",
                    "short_chunk",
                    QUALITY_SHORT_CHUNK,
                    source_path,
                    document,
                    section_anchor=chunk.section_anchor,
                    chunk=chunk,
                )
            )

        if chunk.used_fallback_split:
            issues.append(
                _issue(
                    "warning",
                    "fallback_token_split",
                    QUALITY_FALLBACK_TOKEN_SPLIT,
                    source_path,
                    document,
                    section_anchor=chunk.section_anchor,
                    chunk=chunk,
                )
            )

    for parent in chunks.parents:
        if parent.token_count > config.parent_max_tokens:
            issues.append(
                _issue(
                    "warning",
                    "large_parent",
                    QUALITY_LARGE_PARENT,
                    source_path,
                    document,
                    section_anchor=parent.section_anchor,
                    chunk=parent,
                )
            )

    for section in document.sections:
        for block in section.blocks:
            for link in block.links:
                match = _INTERNAL_LINK.fullmatch(link.target)

                if link.external or not link.safe or match is None:
                    continue

                relative, anchor = match.groups()
                target_id = Path(relative).stem if relative else document.front_matter.document_id

                if target_id not in known_documents or (
                    anchor and anchor not in known_documents[target_id]
                ):
                    issues.append(
                        _issue(
                            "warning",
                            "broken_internal_link",
                            QUALITY_BROKEN_INTERNAL_LINK.format(target=link.target),
                            source_path,
                            document,
                            section_anchor=section.anchor,
                            span=block.span,
                        )
                    )

    references = set(_FOOTNOTE_REFERENCE.findall(document.canonical_text))
    definitions = set(_FOOTNOTE_DEFINITION.findall(document.canonical_text))

    for footnote in sorted(references - definitions):
        issues.append(
            _issue(
                "warning",
                "orphan_footnote",
                QUALITY_ORPHAN_FOOTNOTE.format(footnote=footnote),
                source_path,
                document,
            )
        )

    return issues, covered


def _review_reason(
    document: ParsedDocument,
    chunk: ChunkDraft,
) -> str | None:
    """Mark source structures that the specification requires humans to inspect."""
    reasons: list[str] = []

    blocks = tuple(
        block
        for section in document.sections
        for block in section.blocks
        if block.span.start_offset < chunk.source_span.end_offset
        and block.span.end_offset > chunk.source_span.start_offset
    )

    if any(block.structure_type == StructureType.TABLE for block in blocks):
        reasons.append("table")

    if chunk.is_exception or any(block.is_exception for block in blocks):
        reasons.append("exception")

    if chunk.used_fallback_split and any(
        block.structure_type == StructureType.CODE for block in blocks
    ):
        reasons.append("code_split")

    return ",".join(reasons) or None


def _review_manifest(
    fingerprint: str,
    main_chunks: list[tuple[str, ParsedDocument, ChunkDraft]],
    minimum_review_size: int,
) -> ReviewManifest:
    """Select all mandatory chunks plus a deterministic sample up to the minimum."""
    mandatory = [item for item in main_chunks if _review_reason(item[1], item[2])]
    mandatory_ids = {chunk.id for _path, _document, chunk in mandatory}

    candidates = sorted(
        (item for item in main_chunks if item[2].id not in mandatory_ids),
        key=lambda item: hashlib.sha256(f"{fingerprint}:{item[2].id}".encode()).hexdigest(),
    )

    selected = mandatory + candidates[: max(0, minimum_review_size - len(mandatory))]

    items = tuple(
        ReviewItem(
            chunk_id=chunk.id,
            source_path=source_path,
            document_id=chunk.document_id,
            section_anchor=chunk.section_anchor,
            structure_type=chunk.structure_type,
            source_start_line=chunk.source_span.start_line,
            source_end_line=chunk.source_span.end_line,
            token_count=chunk.token_count,
            is_exception=chunk.is_exception,
            used_fallback_split=chunk.used_fallback_split,
            mandatory_reason=_review_reason(document, chunk),
            source_text=chunk.source_text,
            embedding_text=chunk.embedding_text,
        )
        for source_path, document, chunk in selected
    )

    return ReviewManifest(
        fingerprint=fingerprint,
        minimum_required=minimum_review_size,
        selected=len(items),
        instructions=(
            REVIEW_CONFIRM_SOURCE_TEXT,
            REVIEW_CONFIRM_EMBEDDING_TEXT,
            REVIEW_CONFIRM_STRUCTURE,
            REVIEW_CONFIRM_STATUS,
        ),
        items=items,
    )


def analyze_corpus(
    main_root: Path,
    *,
    fixture_root: Path | None,
    tokenizer: Tokenizer,
    config: ChunkingConfig | None = None,
    minimum_review_size: int = 25,
) -> QualityBundle:
    """Analyze clean sources and fixtures and create a deterministic review sample."""
    effective_config = config or ChunkingConfig()
    main_paths = _discover(main_root)
    fixture_paths = _discover(fixture_root) if fixture_root else []

    labeled_paths = [("main", path) for path in main_paths] + [
        ("fixture", path) for path in fixture_paths
    ]

    fingerprint = _fingerprint(
        labeled_paths,
        effective_config,
    )

    parsed: list[tuple[str, str, ParsedDocument]] = []

    for group, path in labeled_paths:
        raw_bytes, _text = load_source(path)
        relative_root = main_root if group == "main" else fixture_root

        if relative_root is None:
            raise CorpusValidationError(CORPUS_EMPTY)

        source_path = f"{group}/{path.relative_to(relative_root.resolve()).as_posix()}"
        parsed.append(
            (
                group,
                source_path,
                parse_markdown(raw_bytes),
            )
        )

    known_documents = {
        document.front_matter.document_id: {section.anchor for section in document.sections}
        for group, _path, document in parsed
        if group == "main"
    }

    all_chunks: list[tuple[str, str, ParsedDocument, ChunkedDocument]] = []

    for group, source_path, document in parsed:
        source_fingerprint = (
            fingerprint
            if group == "main"
            else hashlib.sha256(f"{fingerprint}:{source_path}".encode()).hexdigest()
        )
        generation_id = uuid5(
            _REPORT_NAMESPACE,
            source_fingerprint,
        )
        chunks = chunk_document(
            document,
            generation_id=generation_id,
            generation_fingerprint=source_fingerprint,
            tokenizer=tokenizer,
            config=effective_config,
        )
        all_chunks.append(
            (
                group,
                source_path,
                document,
                chunks,
            )
        )

    issues: list[QualityIssue] = []
    covered_blocks = 0
    seen_ids: dict[UUID, str] = {}
    main_review_chunks: list[tuple[str, ParsedDocument, ChunkDraft]] = []

    for group, source_path, document, chunks in all_chunks:
        document_issues, document_covered = _document_issues(
            source_path,
            document,
            chunks,
            effective_config,
            known_documents,
        )
        issues.extend(document_issues)
        covered_blocks += document_covered

        for chunk in (*chunks.parents, *chunks.children):
            previous_hash = seen_ids.get(chunk.id)

            if previous_hash is not None:
                issues.append(
                    _issue(
                        "fatal",
                        "duplicate_chunk_id",
                        QUALITY_DUPLICATE_CHUNK_ID,
                        source_path,
                        document,
                        section_anchor=chunk.section_anchor,
                        chunk=chunk,
                    )
                )

            seen_ids[chunk.id] = chunk.content_hash

        if group == "main":
            main_review_chunks.extend(
                (
                    source_path,
                    document,
                    chunk,
                )
                for chunk in chunks.children
            )

    all_children = [
        chunk for _group, _path, _document, chunks in all_chunks for chunk in chunks.children
    ]

    normalized = [" ".join(chunk.source_text.lower().split()) for chunk in all_children]

    duplicate_chunks = sum(count - 1 for count in Counter(normalized).values() if count > 1)

    meaningful_blocks = sum(
        len(section.blocks)
        for _group, _path, document, _chunks in all_chunks
        for section in document.sections
    )

    block_structure_distribution = dict(
        sorted(
            Counter(
                block.structure_type.value
                for _group, _path, document, _chunks in all_chunks
                for section in document.sections
                for block in section.blocks
            ).items()
        )
    )

    chunk_structure_distribution = dict(
        sorted(Counter(chunk.structure_type.value for chunk in all_children).items())
    )

    fatal_count = sum(issue.severity == "fatal" for issue in issues)
    warning_count = sum(issue.severity == "warning" for issue in issues)

    report = QualityReport(
        status="failed" if fatal_count else "passed",
        fingerprint=fingerprint,
        main_documents=len(main_paths),
        fixture_documents=len(fixture_paths),
        sections=sum(len(document.sections) for _group, _path, document, _chunks in all_chunks),
        meaningful_blocks=meaningful_blocks,
        covered_blocks=covered_blocks,
        coverage_ratio=(covered_blocks / meaningful_blocks if meaningful_blocks else 1.0),
        parent_chunks=sum(len(chunks.parents) for _group, _path, _document, chunks in all_chunks),
        child_chunks=len(all_children),
        token_percentiles=_percentiles([chunk.token_count for chunk in all_children]),
        block_structure_distribution=block_structure_distribution,
        chunk_structure_distribution=chunk_structure_distribution,
        duplicate_chunks=duplicate_chunks,
        duplicate_ratio=(duplicate_chunks / len(all_children) if all_children else 0.0),
        fallback_splits=sum(chunk.used_fallback_split for chunk in all_children),
        fatal_count=fatal_count,
        warning_count=warning_count,
        issues=tuple(issues),
    )

    return QualityBundle(
        report=report,
        review=_review_manifest(
            fingerprint,
            main_review_chunks,
            minimum_review_size,
        ),
    )
