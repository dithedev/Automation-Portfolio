"""Discover and load Markdown sources for fingerprinting and ingestion."""

from pathlib import Path

from app.indexing.fingerprints import FingerprintSource
from app.ingestion.errors import CorpusValidationError
from app.ingestion.front_matter import load_source
from app.texts.indexing import INGESTION_NO_SOURCES


def discover_markdown_files(source_root: Path) -> tuple[Path, ...]:
    """Return sorted regular Markdown files under a corpus root without following links."""
    if not source_root.is_dir() or source_root.is_symlink():
        raise CorpusValidationError(INGESTION_NO_SOURCES)

    files = tuple(
        sorted(
            path for path in source_root.rglob("*.md") if path.is_file() and not path.is_symlink()
        )
    )
    if not files:
        raise CorpusValidationError(INGESTION_NO_SOURCES)
    return files


def load_fingerprint_sources(source_root: Path) -> tuple[FingerprintSource, ...]:
    """Bind exact source bytes to corpus-relative POSIX paths for fingerprints."""
    root = source_root.resolve()
    sources: list[FingerprintSource] = []
    for path in discover_markdown_files(root):
        raw_bytes, _text = load_source(path)
        relative = path.resolve().relative_to(root).as_posix()
        sources.append(FingerprintSource(relative_path=relative, content=raw_bytes))
    return tuple(sources)
