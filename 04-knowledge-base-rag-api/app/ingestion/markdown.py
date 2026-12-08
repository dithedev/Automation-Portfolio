"""Build a structure-aware Markdown projection with exact source maps."""

import hashlib
import re
from collections import Counter
from dataclasses import dataclass
from urllib.parse import urlsplit

from markdown_it import MarkdownIt
from markdown_it.token import Token

from app.ingestion.errors import CorpusValidationError
from app.ingestion.front_matter import decode_source, parse_front_matter
from app.ingestion.models import (
    LinkReference,
    MarkdownBlock,
    MarkdownSection,
    ParsedDocument,
    SourceSpan,
    StructureType,
)
from app.texts.ingestion import HEADING_MISSING, SOURCE_SPAN_INVALID

_LINK = re.compile(r"""(?<!!)\[([^\]]+)]\(([^)\s]+)(?:\s+['"][^'"]*['"])?\)""")
_SAFE_SCHEMES = {"", "http", "https", "mailto"}


@dataclass(frozen=True, slots=True)
class _Heading:
    """Carry an AST heading until immutable public sections are assembled."""

    line: int
    end_line: int
    level: int
    title: str
    path: tuple[str, ...]
    anchor: str


@dataclass(frozen=True, slots=True)
class _BlockCandidate:
    """Represent a block token before canonical offsets are attached."""

    start_line: int
    end_line: int
    structure_type: StructureType
    priority: int


def _line_offsets(text: str) -> list[int]:
    """Return character offsets for every zero-based line boundary."""
    offsets = [0]

    for line in text.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))

    if offsets[-1] < len(text):
        offsets.append(len(text))

    return offsets


def _span(
    text: str,
    offsets: list[int],
    start_line: int,
    end_line: int,
) -> SourceSpan:
    """Convert Markdown-it line maps into a verified canonical text span."""
    if start_line < 0 or end_line <= start_line or end_line >= len(offsets):
        raise CorpusValidationError(SOURCE_SPAN_INVALID)

    start_offset = offsets[start_line]
    end_offset = offsets[end_line]

    if not text[start_offset:end_offset]:
        raise CorpusValidationError(SOURCE_SPAN_INVALID)

    return SourceSpan(
        start_line=start_line + 1,
        end_line=end_line,
        start_offset=start_offset,
        end_offset=end_offset,
    )


def _slug(title: str, counts: Counter[str]) -> str:
    """Match the corpus validator's deterministic GitHub-style anchors."""
    base = re.sub(r"[^\w\- ]", "", title.strip().lower()).replace(" ", "-") or "section"
    occurrence = counts[base]
    counts[base] += 1

    return base if occurrence == 0 else f"{base}-{occurrence}"


def _headings(tokens: list[Token]) -> list[_Heading]:
    """Extract headings and their hierarchical paths from block tokens."""
    headings: list[_Heading] = []
    path: list[str] = []
    counts: Counter[str] = Counter()

    for index, token in enumerate(tokens):
        if token.type != "heading_open" or token.map is None:
            continue

        level = int(token.tag[1])
        title = tokens[index + 1].content.strip()
        path[level - 1 :] = [title]

        headings.append(
            _Heading(
                line=token.map[0],
                end_line=token.map[1],
                level=level,
                title=title,
                path=tuple(path),
                anchor=_slug(title, counts),
            )
        )

    return headings


def _block_candidates(tokens: list[Token]) -> list[_BlockCandidate]:
    """Select outer containers so nested list/table tokens are not duplicated."""
    kinds = {
        "table_open": (StructureType.TABLE, 0),
        "bullet_list_open": (StructureType.LIST, 1),
        "ordered_list_open": (StructureType.LIST, 1),
        "blockquote_open": (StructureType.BLOCKQUOTE, 2),
        "fence": (StructureType.CODE, 3),
        "code_block": (StructureType.CODE, 3),
        "paragraph_open": (StructureType.PARAGRAPH, 4),
    }

    candidates = [
        _BlockCandidate(
            token.map[0],
            token.map[1],
            *kinds[token.type],
        )
        for token in tokens
        if token.type in kinds and token.map is not None
    ]

    candidates.sort(
        key=lambda item: (
            item.start_line,
            item.priority,
            -item.end_line,
        )
    )

    selected: list[_BlockCandidate] = []

    for candidate in candidates:
        if any(
            outer.start_line <= candidate.start_line and candidate.end_line <= outer.end_line
            for outer in selected
        ):
            continue

        selected.append(candidate)

    return sorted(
        selected,
        key=lambda item: (
            item.start_line,
            item.end_line,
        ),
    )


def _links(text: str) -> tuple[LinkReference, ...]:
    """Classify Markdown links without fetching or executing their targets."""
    references: list[LinkReference] = []

    for label, target in _LINK.findall(text):
        parsed = urlsplit(target)
        scheme = parsed.scheme.lower()

        references.append(
            LinkReference(
                label=label,
                target=target,
                safe=(scheme in _SAFE_SCHEMES and not target.startswith("//")),
                external=scheme in {"http", "https", "mailto"},
            )
        )

    return tuple(references)


def parse_markdown(raw_bytes: bytes) -> ParsedDocument:
    """Parse one source while retaining exact bytes, structures, and spans."""
    canonical_text = decode_source(raw_bytes)
    front_matter, body_start = parse_front_matter(canonical_text)
    offsets = _line_offsets(canonical_text)
    body_start_line = canonical_text.count("\n", 0, body_start)

    parser = MarkdownIt(
        "commonmark",
        {"html": False},
    ).enable("table")

    tokens = parser.parse(canonical_text)

    headings = [heading for heading in _headings(tokens) if heading.line >= body_start_line]

    if not headings:
        raise CorpusValidationError(HEADING_MISSING)

    candidates = [
        candidate
        for candidate in _block_candidates(tokens)
        if candidate.start_line >= body_start_line
    ]

    sections: list[MarkdownSection] = []
    block_ordinal = 0
    final_line = len(offsets) - 1

    for section_ordinal, heading in enumerate(headings):
        if section_ordinal + 1 < len(headings):
            section_end = headings[section_ordinal + 1].line
        else:
            section_end = final_line

        blocks: list[MarkdownBlock] = []

        for candidate in candidates:
            if candidate.start_line < heading.end_line or candidate.start_line >= section_end:
                continue

            span = _span(
                canonical_text,
                offsets,
                candidate.start_line,
                candidate.end_line,
            )
            block_text = canonical_text[span.start_offset : span.end_offset]

            blocks.append(
                MarkdownBlock(
                    ordinal=block_ordinal,
                    structure_type=candidate.structure_type,
                    span=span,
                    text=block_text,
                    links=(
                        _links(block_text) if candidate.structure_type != StructureType.CODE else ()
                    ),
                    # EN exception-lexicon tagging is off; field retained for schema/pack hooks.
                    is_exception=False,
                )
            )
            block_ordinal += 1

        sections.append(
            MarkdownSection(
                ordinal=section_ordinal,
                heading=heading.title,
                heading_level=heading.level,
                heading_path=heading.path,
                anchor=heading.anchor,
                span=_span(
                    canonical_text,
                    offsets,
                    heading.line,
                    section_end,
                ),
                blocks=tuple(blocks),
            )
        )

    body_span = SourceSpan(
        start_line=body_start_line + 1,
        end_line=final_line,
        start_offset=body_start,
        end_offset=len(canonical_text),
    )

    return ParsedDocument(
        front_matter=front_matter,
        raw_bytes=raw_bytes,
        canonical_text=canonical_text,
        content_hash=hashlib.sha256(raw_bytes).hexdigest(),
        body_span=body_span,
        sections=tuple(sections),
    )
