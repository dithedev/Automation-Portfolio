"""Build deterministic corpus, configuration, prompt, and model fingerprints."""

import hashlib
import json
from pathlib import PurePosixPath
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.constants import (
    BM25_MODEL_NAME,
    DENSE_VECTOR_NAME,
    GENERATION_FINGERPRINT_VERSION,
    SPARSE_VECTOR_NAME,
)
from app.ingestion.models import ChunkingConfig
from app.texts.ingestion import (
    FINGERPRINT_INPUT_EMPTY,
    FINGERPRINT_PROMPT_DUPLICATE,
    FINGERPRINT_SOURCE_PATH_DUPLICATE,
    FINGERPRINT_SOURCE_PATH_INVALID,
    VALUE_BLANK,
)


class FingerprintRecord(BaseModel):
    """Reject unknown fields and prevent fingerprint inputs from changing in place."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class FingerprintSource(FingerprintRecord):
    """Bind one normalized corpus-relative path to its exact source bytes."""

    relative_path: str = Field(min_length=1)
    content: bytes = Field(min_length=1)

    @field_validator("relative_path")
    @classmethod
    def normalized_relative_path(cls, value: str) -> str:
        """Reject absolute, traversing, platform-dependent, or noncanonical paths."""
        path = PurePosixPath(value)
        if (
            value != value.strip()
            or "\\" in value
            or path.is_absolute()
            or path.as_posix() != value
            or any(part in {"", ".", ".."} for part in value.split("/"))
        ):
            raise ValueError(FINGERPRINT_SOURCE_PATH_INVALID)
        return value


class PromptFingerprint(FingerprintRecord):
    """Identify one immutable prompt version included in a generation build."""

    name: str = Field(min_length=1)
    version: str = Field(min_length=1)
    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("name", "version")
    @classmethod
    def nonblank(cls, value: str) -> str:
        """Reject prompt identities made only from whitespace."""
        if not value.strip():
            raise ValueError(VALUE_BLANK)
        return value


class GenerationFingerprintInput(FingerprintRecord):
    """Collect every output-affecting input required before expensive ingestion."""

    sources: tuple[FingerprintSource, ...]
    chunking: ChunkingConfig
    embedding_model: str = Field(min_length=1)
    embedding_dimensions: int = Field(gt=0)
    answer_model: str = Field(min_length=1)
    prompts: tuple[PromptFingerprint, ...] = ()

    @field_validator("embedding_model", "answer_model")
    @classmethod
    def model_nonblank(cls, value: str) -> str:
        """Reject model identifiers made only from whitespace."""
        if not value.strip():
            raise ValueError(VALUE_BLANK)
        return value

    @model_validator(mode="after")
    def unique_inputs(self) -> Self:
        """Require at least one source and unambiguous path and prompt identities."""
        if not self.sources:
            raise ValueError(FINGERPRINT_INPUT_EMPTY)

        source_paths = [source.relative_path for source in self.sources]
        if len(source_paths) != len(set(source_paths)):
            raise ValueError(FINGERPRINT_SOURCE_PATH_DUPLICATE)

        prompt_keys = [(prompt.name, prompt.version) for prompt in self.prompts]
        if len(prompt_keys) != len(set(prompt_keys)):
            raise ValueError(FINGERPRINT_PROMPT_DUPLICATE)

        return self


class GenerationFingerprints(FingerprintRecord):
    """Expose component hashes and the final generation identity for traceability."""

    corpus: str = Field(pattern=r"^[0-9a-f]{64}$")
    configuration: str = Field(pattern=r"^[0-9a-f]{64}$")
    prompts: str = Field(pattern=r"^[0-9a-f]{64}$")
    models: str = Field(pattern=r"^[0-9a-f]{64}$")
    generation: str = Field(pattern=r"^[0-9a-f]{64}$")


def _digest(value: object) -> str:
    """Hash a canonical JSON projection with explicit UTF-8 encoding."""
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_generation_fingerprints(
    inputs: GenerationFingerprintInput,
) -> GenerationFingerprints:
    """Create order-independent component hashes and one versioned generation hash."""
    corpus = _digest(
        [
            {
                "content_hash": hashlib.sha256(source.content).hexdigest(),
                "relative_path": source.relative_path,
            }
            for source in sorted(inputs.sources, key=lambda item: item.relative_path)
        ]
    )

    configuration = _digest(
        {
            "chunking": inputs.chunking.model_dump(mode="json"),
            "dense_vector_name": DENSE_VECTOR_NAME,
            "fingerprint_version": GENERATION_FINGERPRINT_VERSION,
            "sparse_model": BM25_MODEL_NAME,
            "sparse_vector_name": SPARSE_VECTOR_NAME,
        }
    )

    prompts = _digest(
        [
            prompt.model_dump(mode="json")
            for prompt in sorted(
                inputs.prompts,
                key=lambda item: (item.name, item.version),
            )
        ]
    )

    models = _digest(
        {
            "answer_model": inputs.answer_model,
            "embedding_dimensions": inputs.embedding_dimensions,
            "embedding_model": inputs.embedding_model,
        }
    )

    generation = _digest(
        {
            "configuration": configuration,
            "corpus": corpus,
            "fingerprint_version": GENERATION_FINGERPRINT_VERSION,
            "models": models,
            "prompts": prompts,
        }
    )

    return GenerationFingerprints(
        corpus=corpus,
        configuration=configuration,
        prompts=prompts,
        models=models,
        generation=generation,
    )
