"""Create deterministic parent and structure-aware child chunks."""

import hashlib
import re
from dataclasses import dataclass
from uuid import UUID, uuid5

from app.ingestion.errors import CorpusValidationError
from app.ingestion.models import (
    ChunkDraft,
    ChunkedDocument,
    ChunkingConfig,
    ChunkKind,
    MarkdownBlock,
    MarkdownSection,
    ParsedDocument,
    SourceSpan,
    StructureType,
)
from app.ingestion.tokenization import Tokenizer
from app.texts.ingestion import (
    CHUNK_HARD_LIMIT,
    CHUNK_SOURCE_INVALID,
    GENERATION_FINGERPRINT_INVALID,
)

_CHUNK_NAMESPACE = UUID("61f6eb54-d9ee-51b3-82ae-7e164e8c35bb")
_SECTION_NAMESPACE = UUID("9dbb3371-2d78-53df-9e0b-bce1f07de7c8")
_FINGERPRINT = re.compile(r"^[0-9a-f]{64}$")
_LIST_ITEM = re.compile(r"^(?: {0,3})(?:[-+*]|\d+[.)])\s+")
_SENTENCE_BOUNDARY = re.compile(r"[.!?](?:[\"')\]]*)\s+")


@dataclass(frozen=True, slots=True)
class _Unit:
    """Carry one exact source slice and optional retrieval-only context."""

    span: SourceSpan
    source_text: str
    structure_type: StructureType
    context: str = ""
    relation_targets: tuple[str, ...] = ()
    is_exception: bool = False
    used_fallback_split: bool = False


def _hash(text: str) -> str:
    """Return a stable lowercase SHA-256 digest for UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _heading_context(
    section: MarkdownSection,
) -> str:
    """Render structural context separately from canonical source text."""
    return "Heading: " + " > ".join(section.heading_path)


def _embedding_text(
    section: MarkdownSection,
    source_text: str,
    context: str = "",
) -> str:
    """Combine headings and optional repeated structure with source."""
    parts = [_heading_context(section)]

    if context:
        parts.append(context.rstrip())

    parts.append(source_text.strip())
    return "\n\n".join(parts)


def _span_from_offsets(
    document: ParsedDocument,
    start_offset: int,
    end_offset: int,
) -> SourceSpan:
    """Build a 1-based source map for an exact canonical substring."""
    return SourceSpan(
        start_line=(
            document.canonical_text.count(
                "\n",
                0,
                start_offset,
            )
            + 1
        ),
        end_line=(
            document.canonical_text.count(
                "\n",
                0,
                end_offset - 1,
            )
            + 1
        ),
        start_offset=start_offset,
        end_offset=end_offset,
    )


def _preferred_cut(
    text: str,
    maximum: int,
) -> int:
    """Prefer a line or word boundary near a character limit."""
    if maximum >= len(text):
        return len(text)

    window_start = max(
        1,
        maximum // 2,
    )

    for separator in ("\n", " "):
        boundary = text.rfind(
            separator,
            window_start,
            maximum + 1,
        )

        if boundary > 0:
            return boundary + len(separator)

    return maximum


def _largest_prefix(
    text: str,
    budget: int,
    tokenizer: Tokenizer,
) -> int:
    """Find the longest nonempty character prefix within a token budget."""
    low = 1
    high = len(text)
    best = 0

    while low <= high:
        middle = (low + high) // 2

        if tokenizer.count(text[:middle]) <= budget:
            best = middle
            low = middle + 1
        else:
            high = middle - 1

    if best == 0:
        return 1

    return _preferred_cut(
        text,
        best,
    )


def _largest_suffix(
    text: str,
    budget: int,
    tokenizer: Tokenizer,
) -> str:
    """Return the largest complete-sentence suffix within the token budget."""
    if budget <= 0:
        return ""

    stripped = text.strip()
    if not stripped:
        return ""

    if tokenizer.count(stripped) <= budget:
        return stripped

    starts = (match.end() for match in _SENTENCE_BOUNDARY.finditer(stripped))

    for start in starts:
        candidate = stripped[start:].strip()

        if candidate and tokenizer.count(candidate) <= budget:
            return candidate

    return ""


def _split_text(
    document: ParsedDocument,
    block: MarkdownBlock,
    budget: int,
    tokenizer: Tokenizer,
    *,
    context: str = "",
) -> list[_Unit]:
    """Split an oversized source block without losing exact spans."""
    units: list[_Unit] = []
    cursor = 0

    while cursor < len(block.text):
        cut = _largest_prefix(
            block.text[cursor:],
            budget,
            tokenizer,
        )
        piece = block.text[cursor : cursor + cut]
        start = block.span.start_offset + cursor
        end = start + len(piece)

        units.append(
            _Unit(
                span=_span_from_offsets(
                    document,
                    start,
                    end,
                ),
                source_text=piece,
                structure_type=block.structure_type,
                context=context,
                relation_targets=tuple(link.target for link in block.links),
                is_exception=block.is_exception,
                used_fallback_split=True,
            )
        )

        cursor += cut

    return units


def _line_slices(
    block: MarkdownBlock,
) -> list[tuple[int, int, str]]:
    """Return block-relative offsets and lines including terminators."""
    slices: list[tuple[int, int, str]] = []
    cursor = 0

    for line in block.text.splitlines(keepends=True):
        slices.append(
            (
                cursor,
                cursor + len(line),
                line,
            )
        )
        cursor += len(line)

    if cursor < len(block.text):
        slices.append(
            (
                cursor,
                len(block.text),
                block.text[cursor:],
            )
        )

    return slices


def _table_units(
    document: ParsedDocument,
    section: MarkdownSection,
    block: MarkdownBlock,
    budget: int,
    tokenizer: Tokenizer,
) -> list[_Unit]:
    """Split rows while repeating columns only in embedding context."""
    heading_tokens = tokenizer.count(_heading_context(section) + "\n\n")
    hard_max = budget + heading_tokens
    lines = _line_slices(block)

    if len(lines) < 3:
        return _split_text(
            document,
            block,
            budget,
            tokenizer,
        )

    header_end = lines[1][1]
    header = block.text[:header_end]
    groups: list[tuple[int, int]] = []
    start = 0
    end = header_end

    for row_start, row_end, _line in lines[2:]:
        candidate_end = row_end
        source = block.text[start:candidate_end]
        context = "" if start == 0 else f"Table columns:\n{header}"

        if (
            tokenizer.count(
                _embedding_text(
                    section,
                    source,
                    context,
                )
            )
            <= hard_max
        ):
            end = candidate_end
            continue

        if end <= start:
            table_context = f"Table columns:\n{header}"

            return _split_text(
                document,
                block,
                max(
                    1,
                    budget - tokenizer.count(table_context + "\n\n"),
                ),
                tokenizer,
                context=table_context,
            )

        groups.append(
            (
                start,
                end,
            )
        )
        start = row_start
        end = row_end

    groups.append(
        (
            start,
            end,
        )
    )

    units: list[_Unit] = []

    for start, end in groups:
        source = block.text[start:end]
        context = "" if start == 0 else f"Table columns:\n{header}"
        absolute_start = block.span.start_offset + start

        units.append(
            _Unit(
                span=_span_from_offsets(
                    document,
                    absolute_start,
                    absolute_start + len(source),
                ),
                source_text=source,
                structure_type=StructureType.TABLE,
                context=context,
                relation_targets=tuple(link.target for link in block.links),
                is_exception=block.is_exception,
            )
        )

    return units


def _list_units(
    document: ParsedDocument,
    section: MarkdownSection,
    block: MarkdownBlock,
    budget: int,
    tokenizer: Tokenizer,
    introduction: str,
) -> list[_Unit]:
    """Split at list item boundaries and retain its introduction."""
    heading_tokens = tokenizer.count(_heading_context(section) + "\n\n")
    hard_max = budget + heading_tokens
    lines = _line_slices(block)
    starts = [start for start, _end, line in lines if _LIST_ITEM.match(line)]

    if len(starts) < 2:
        return _split_text(
            document,
            block,
            max(
                1,
                budget - tokenizer.count(introduction + "\n\n"),
            ),
            tokenizer,
            context=introduction,
        )

    starts.append(len(block.text))
    groups: list[tuple[int, int]] = []
    group_start = starts[0]
    group_end = starts[1]

    for index in range(
        1,
        len(starts) - 1,
    ):
        candidate_end = starts[index + 1]
        source = block.text[group_start:candidate_end]

        if (
            tokenizer.count(
                _embedding_text(
                    section,
                    source,
                    introduction,
                )
            )
            <= hard_max
        ):
            group_end = candidate_end
        else:
            groups.append(
                (
                    group_start,
                    group_end,
                )
            )
            group_start = starts[index]
            group_end = candidate_end

    groups.append(
        (
            group_start,
            group_end,
        )
    )

    units: list[_Unit] = []

    for start, end in groups:
        source = block.text[start:end]
        absolute_start = block.span.start_offset + start

        if (
            tokenizer.count(
                _embedding_text(
                    section,
                    source,
                    introduction,
                )
            )
            > hard_max
        ):
            return _split_text(
                document,
                block,
                max(
                    1,
                    budget - tokenizer.count(introduction + "\n\n"),
                ),
                tokenizer,
                context=introduction,
            )

        units.append(
            _Unit(
                span=_span_from_offsets(
                    document,
                    absolute_start,
                    absolute_start + len(source),
                ),
                source_text=source,
                structure_type=StructureType.LIST,
                context=introduction,
                relation_targets=tuple(link.target for link in block.links),
                is_exception=block.is_exception,
            )
        )

    return units


def _units(
    document: ParsedDocument,
    section: MarkdownSection,
    tokenizer: Tokenizer,
    config: ChunkingConfig,
) -> list[_Unit]:
    """Convert blocks to bounded units before neighboring blocks are packed."""
    units: list[_Unit] = []
    heading_tokens = tokenizer.count(_heading_context(section) + "\n\n")
    budget = max(
        1,
        config.hard_max_tokens - heading_tokens,
    )
    previous_paragraph = ""

    for block in section.blocks:
        embedding = _embedding_text(
            section,
            block.text,
        )

        if tokenizer.count(embedding) <= config.hard_max_tokens:
            units.append(
                _Unit(
                    span=block.span,
                    source_text=block.text,
                    structure_type=block.structure_type,
                    relation_targets=tuple(link.target for link in block.links),
                    is_exception=block.is_exception,
                )
            )
        elif block.structure_type == StructureType.TABLE:
            units.extend(
                _table_units(
                    document,
                    section,
                    block,
                    budget,
                    tokenizer,
                )
            )
        elif block.structure_type == StructureType.LIST:
            introduction = (
                "List introduction:\n" + previous_paragraph.strip()
                if previous_paragraph.rstrip().endswith(":")
                else ""
            )

            units.extend(
                _list_units(
                    document,
                    section,
                    block,
                    budget,
                    tokenizer,
                    introduction,
                )
            )
        else:
            units.extend(
                _split_text(
                    document,
                    block,
                    budget,
                    tokenizer,
                )
            )

        previous_paragraph = block.text if block.structure_type == StructureType.PARAGRAPH else ""

    return units


def _pack_units(
    document: ParsedDocument,
    section: MarkdownSection,
    units: list[_Unit],
    tokenizer: Tokenizer,
    config: ChunkingConfig,
) -> list[_Unit]:
    """Pack neighboring blocks without crossing the hard maximum."""
    if not units:
        return []

    groups: list[list[_Unit]] = []
    current: list[_Unit] = []

    for unit in units:
        candidate = [
            *current,
            unit,
        ]
        start = candidate[0].span.start_offset
        end = candidate[-1].span.end_offset
        source = document.canonical_text[start:end]
        context = "\n\n".join(item.context for item in candidate if item.context)
        tokens = tokenizer.count(
            _embedding_text(
                section,
                source,
                context,
            )
        )

        current_tokens = (
            tokenizer.count(
                _embedding_text(
                    section,
                    document.canonical_text[
                        current[0].span.start_offset : current[-1].span.end_offset
                    ],
                    "\n\n".join(item.context for item in current if item.context),
                )
            )
            if current
            else 0
        )

        if (
            not current
            or tokens <= config.target_tokens
            or (current_tokens < config.soft_min_tokens and tokens <= config.hard_max_tokens)
        ):
            current = candidate
        else:
            groups.append(current)
            current = [unit]

    if current:
        groups.append(current)

    packed: list[_Unit] = []

    for index, group in enumerate(groups):
        start = group[0].span.start_offset
        end = group[-1].span.end_offset
        structures = {item.structure_type for item in group}
        contexts = list(dict.fromkeys(item.context for item in group if item.context))
        source_text = document.canonical_text[start:end]

        if index > 0 and config.overlap_tokens > 0:
            overlap = _largest_suffix(
                groups[index - 1][-1].source_text,
                config.overlap_tokens,
                tokenizer,
            )

            if overlap:
                overlap_context = "Previous context:\n" + overlap
                candidate_context = "\n\n".join(
                    (
                        *contexts,
                        overlap_context,
                    )
                )

                if (
                    tokenizer.count(
                        _embedding_text(
                            section,
                            source_text,
                            candidate_context,
                        )
                    )
                    <= config.hard_max_tokens
                ):
                    contexts.append(overlap_context)

        packed.append(
            _Unit(
                span=_span_from_offsets(
                    document,
                    start,
                    end,
                ),
                source_text=source_text,
                structure_type=(structures.pop() if len(structures) == 1 else StructureType.MIXED),
                context="\n\n".join(contexts),
                relation_targets=tuple(
                    dict.fromkeys(target for item in group for target in item.relation_targets)
                ),
                is_exception=any(item.is_exception for item in group),
                used_fallback_split=any(item.used_fallback_split for item in group),
            )
        )

    return packed


def _chunk_id(
    generation_fingerprint: str,
    document: ParsedDocument,
    section: MarkdownSection,
    kind: ChunkKind,
    span: SourceSpan,
) -> UUID:
    """Derive identity from generation and immutable source coordinates."""
    metadata = document.front_matter
    name = "|".join(
        (
            generation_fingerprint,
            metadata.document_id,
            metadata.version,
            section.anchor,
            kind.value,
            str(span.start_offset),
            str(span.end_offset),
        )
    )

    return uuid5(
        _CHUNK_NAMESPACE,
        name,
    )


def _section_id(
    generation_fingerprint: str,
    document: ParsedDocument,
    section: MarkdownSection,
) -> UUID:
    """Derive a generation-scoped identity for one immutable section."""
    metadata = document.front_matter
    name = "|".join(
        (
            generation_fingerprint,
            metadata.document_id,
            metadata.version,
            section.anchor,
            str(section.span.start_offset),
            str(section.span.end_offset),
        )
    )

    return uuid5(
        _SECTION_NAMESPACE,
        name,
    )


def _draft(
    *,
    document: ParsedDocument,
    section: MarkdownSection,
    generation_id: UUID,
    generation_fingerprint: str,
    section_id: UUID,
    kind: ChunkKind,
    parent_id: UUID | None,
    unit: _Unit,
    tokenizer: Tokenizer,
) -> ChunkDraft:
    """Build one chunk and verify exact source reconstruction."""
    source = document.canonical_text[unit.span.start_offset : unit.span.end_offset]

    if source != unit.source_text:
        raise CorpusValidationError(CHUNK_SOURCE_INVALID)

    embedding = _embedding_text(
        section,
        source,
        unit.context,
    )
    metadata = document.front_matter

    return ChunkDraft(
        id=_chunk_id(
            generation_fingerprint,
            document,
            section,
            kind,
            unit.span,
        ),
        generation_id=generation_id,
        document_id=metadata.document_id,
        document_version=metadata.version,
        section_id=section_id,
        section_anchor=section.anchor,
        heading_path=section.heading_path,
        kind=kind,
        parent_id=parent_id,
        source_span=unit.span,
        source_text=source,
        embedding_text=embedding,
        content_hash=_hash(source),
        embedding_hash=_hash(embedding),
        token_count=tokenizer.count(embedding),
        language=metadata.language,
        authority=metadata.authority,
        effective_from=metadata.effective_from,
        effective_to=metadata.effective_to,
        topics=metadata.topics,
        structure_type=unit.structure_type,
        relation_targets=unit.relation_targets,
        is_exception=unit.is_exception,
        used_fallback_split=unit.used_fallback_split,
    )


def chunk_document(
    document: ParsedDocument,
    *,
    generation_id: UUID,
    generation_fingerprint: str,
    tokenizer: Tokenizer,
    config: ChunkingConfig | None = None,
) -> ChunkedDocument:
    """Create section parents and bounded linked retrieval children."""
    if not _FINGERPRINT.fullmatch(generation_fingerprint):
        raise CorpusValidationError(GENERATION_FINGERPRINT_INVALID)

    effective_config = config or ChunkingConfig()
    parents: list[ChunkDraft] = []
    children: list[ChunkDraft] = []

    for section in document.sections:
        section_id = _section_id(
            generation_fingerprint,
            document,
            section,
        )
        parent_unit = _Unit(
            span=section.span,
            source_text=document.canonical_text[
                section.span.start_offset : section.span.end_offset
            ],
            structure_type=StructureType.MIXED,
            relation_targets=tuple(
                dict.fromkeys(link.target for block in section.blocks for link in block.links)
            ),
            is_exception=any(block.is_exception for block in section.blocks),
        )

        parent = _draft(
            document=document,
            section=section,
            generation_id=generation_id,
            generation_fingerprint=(generation_fingerprint),
            section_id=section_id,
            kind=ChunkKind.PARENT,
            parent_id=None,
            unit=parent_unit,
            tokenizer=tokenizer,
        )
        parents.append(parent)

        section_children = [
            _draft(
                document=document,
                section=section,
                generation_id=generation_id,
                generation_fingerprint=(generation_fingerprint),
                section_id=section_id,
                kind=ChunkKind.CHILD,
                parent_id=parent.id,
                unit=unit,
                tokenizer=tokenizer,
            )
            for unit in _pack_units(
                document,
                section,
                _units(
                    document,
                    section,
                    tokenizer,
                    effective_config,
                ),
                tokenizer,
                effective_config,
            )
        ]

        for child in section_children:
            if child.token_count > effective_config.hard_max_tokens:
                raise CorpusValidationError(CHUNK_HARD_LIMIT)

        children.extend(section_children)

    linked = [
        child.model_copy(
            update={
                "previous_chunk_id": (children[index - 1].id if index > 0 else None),
                "next_chunk_id": (children[index + 1].id if index + 1 < len(children) else None),
            }
        )
        for index, child in enumerate(children)
    ]

    return ChunkedDocument(
        parents=tuple(parents),
        children=tuple(linked),
    )
