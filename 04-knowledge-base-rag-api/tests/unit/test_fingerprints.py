"""Verify deterministic generation fingerprints and input validation."""

import hashlib

import pytest
from pydantic import ValidationError

from app.indexing.fingerprints import (
    FingerprintSource,
    GenerationFingerprintInput,
    PromptFingerprint,
    build_generation_fingerprints,
)
from app.ingestion.models import ChunkingConfig


def _hash(value: str) -> str:
    """Create one valid prompt content hash."""
    return hashlib.sha256(value.encode()).hexdigest()


def _inputs() -> GenerationFingerprintInput:
    """Create a complete fingerprint fixture with deliberately unsorted inputs."""
    return GenerationFingerprintInput(
        sources=(
            FingerprintSource(
                relative_path="policies/refunds.md",
                content=b"refunds",
            ),
            FingerprintSource(
                relative_path="billing.md",
                content=b"billing",
            ),
        ),
        chunking=ChunkingConfig(),
        embedding_model="text-embedding-3-small",
        embedding_dimensions=1536,
        answer_model="gpt-6-luna",
        prompts=(
            PromptFingerprint(
                name="answer",
                version="2",
                content_hash=_hash("answer"),
            ),
            PromptFingerprint(
                name="analysis",
                version="1",
                content_hash=_hash("analysis"),
            ),
        ),
    )


def test_fingerprint_is_stable_when_source_and_prompt_order_changes() -> None:
    """Treat corpus and prompt collections as ordered by identity, not discovery order."""
    original = _inputs()
    reordered = original.model_copy(
        update={
            "sources": tuple(reversed(original.sources)),
            "prompts": tuple(reversed(original.prompts)),
        }
    )

    assert build_generation_fingerprints(original) == build_generation_fingerprints(reordered)


def test_fingerprint_matches_golden_digest_for_fixture_bytes() -> None:
    """Pin one generation hash so a broken but symmetric hasher cannot pass silently."""
    fingerprints = build_generation_fingerprints(_inputs())
    assert fingerprints.generation == (
        "1af667c4604d0db1300c6d7640d029001a971f5baeaf2a803acea8d34b52a239"
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        (
            "sources",
            (
                FingerprintSource(
                    relative_path="billing.md",
                    content=b"changed",
                ),
            ),
        ),
        ("chunking", ChunkingConfig(target_tokens=351)),
        ("embedding_model", "different-embedding-model"),
        ("embedding_dimensions", 1024),
        ("answer_model", "different-answer-model"),
        (
            "prompts",
            (
                PromptFingerprint(
                    name="answer",
                    version="3",
                    content_hash=_hash("new"),
                ),
            ),
        ),
    ],
)
def test_output_affecting_changes_create_a_new_generation_fingerprint(
    field: str,
    value: object,
) -> None:
    """Invalidate the generation identity whenever a declared build input changes."""
    original = _inputs()
    changed = original.model_copy(update={field: value})

    assert (
        build_generation_fingerprints(original).generation
        != build_generation_fingerprints(changed).generation
    )


@pytest.mark.parametrize(
    "path",
    [
        "/absolute.md",
        "../escape.md",
        "a\\windows.md",
        "a//b.md",
    ],
)
def test_rejects_unsafe_or_nonnormalized_source_paths(path: str) -> None:
    """Keep platform and traversal artifacts out of generation identities."""
    with pytest.raises(ValidationError):
        FingerprintSource(
            relative_path=path,
            content=b"content",
        )


def test_rejects_duplicate_source_and_prompt_identities() -> None:
    """Prevent ambiguous manifests before hashing them."""
    inputs = _inputs()

    with pytest.raises(ValidationError):
        GenerationFingerprintInput(
            **inputs.model_dump(exclude={"sources"}),
            sources=(
                inputs.sources[0],
                inputs.sources[0],
            ),
        )

    with pytest.raises(ValidationError):
        GenerationFingerprintInput(
            **inputs.model_dump(exclude={"prompts"}),
            prompts=(
                inputs.prompts[0],
                inputs.prompts[0],
            ),
        )
