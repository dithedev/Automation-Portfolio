"""Decode Markdown sources and validate strict YAML front matter safely."""

from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from app.ingestion.errors import CorpusValidationError
from app.ingestion.models import FrontMatter
from app.texts.ingestion import (
    BODY_EMPTY,
    CORPUS_FILE_TOO_LARGE,
    CORPUS_INVALID_UTF8,
    CORPUS_NUL_BYTE,
    FRONT_MATTER_DUPLICATE_KEY,
    FRONT_MATTER_INVALID,
    FRONT_MATTER_MISSING,
    FRONT_MATTER_NOT_MAPPING,
    FRONT_MATTER_UNCLOSED,
    SOURCE_PATH_INVALID,
)

MAX_SOURCE_BYTES = 2 * 1024 * 1024


class UniqueSafeLoader(yaml.SafeLoader):
    """Load only safe YAML values and reject keys hidden by later duplicates."""


def _mapping(
    loader: UniqueSafeLoader,
    node: yaml.MappingNode,
    deep: bool = False,
) -> dict[Any, Any]:
    """Construct a mapping only when every key occurs once."""
    result: dict[Any, Any] = {}

    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)

        if key in result:
            raise CorpusValidationError(FRONT_MATTER_DUPLICATE_KEY.format(key=key))

        result[key] = loader.construct_object(value_node, deep=deep)

    return result


UniqueSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _mapping,
)


def decode_source(raw_bytes: bytes) -> str:
    """Decode bounded UTF-8 input without silently changing its source offsets."""
    if len(raw_bytes) > MAX_SOURCE_BYTES:
        raise CorpusValidationError(CORPUS_FILE_TOO_LARGE)

    if b"\x00" in raw_bytes:
        raise CorpusValidationError(CORPUS_NUL_BYTE)

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as error:
        raise CorpusValidationError(CORPUS_INVALID_UTF8) from error

    if text.startswith("\ufeff"):
        raise CorpusValidationError(CORPUS_INVALID_UTF8)

    return text


def load_source(path: Path) -> tuple[bytes, str]:
    """Read one regular Markdown file without following a symbolic link."""
    if path.is_symlink() or not path.is_file() or path.suffix.lower() != ".md":
        raise CorpusValidationError(FRONT_MATTER_INVALID.format(details=SOURCE_PATH_INVALID))

    raw_bytes = path.read_bytes()
    return raw_bytes, decode_source(raw_bytes)


def parse_front_matter(text: str) -> tuple[FrontMatter, int]:
    """Return validated metadata and the canonical body start offset."""
    lines = text.splitlines(keepends=True)

    if not lines or lines[0].rstrip("\r\n") != "---":
        raise CorpusValidationError(FRONT_MATTER_MISSING)

    closing_index = next(
        (index for index, line in enumerate(lines[1:], start=1) if line.rstrip("\r\n") == "---"),
        None,
    )

    if closing_index is None:
        raise CorpusValidationError(FRONT_MATTER_UNCLOSED)

    body_start = sum(len(line) for line in lines[: closing_index + 1])

    if not text[body_start:].strip():
        raise CorpusValidationError(BODY_EMPTY)

    yaml_text = "".join(lines[1:closing_index])

    try:
        payload = yaml.load(yaml_text, Loader=UniqueSafeLoader)
    except CorpusValidationError:
        raise
    except yaml.YAMLError as error:
        raise CorpusValidationError(FRONT_MATTER_INVALID.format(details=str(error))) from error

    if not isinstance(payload, dict):
        raise CorpusValidationError(FRONT_MATTER_NOT_MAPPING)

    try:
        return FrontMatter.model_validate(payload), body_start
    except ValidationError as error:
        raise CorpusValidationError(FRONT_MATTER_INVALID.format(details=str(error))) from error
