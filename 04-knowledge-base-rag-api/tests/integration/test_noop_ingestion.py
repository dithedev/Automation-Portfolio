"""Verify identical corpus fingerprints stop before provider and index work."""

import hashlib
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.domain.models import GenerationScope
from app.indexing.fingerprints import (
    FingerprintSource,
    GenerationFingerprintInput,
    PromptFingerprint,
    build_generation_fingerprints,
)
from app.indexing.preflight import IngestionDecision, IngestionPreflight
from app.ingestion.models import ChunkingConfig
from app.repositories.database import Database
from app.repositories.tables import generations
from app.repositories.unit_of_work import UnitOfWork

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _hash(value: str) -> str:
    """Create a stable prompt or test-data hash."""
    return hashlib.sha256(value.encode()).hexdigest()


def _inputs(content: bytes = b"exact corpus bytes") -> GenerationFingerprintInput:
    """Create the complete set of output-affecting ingestion inputs."""
    return GenerationFingerprintInput(
        sources=(
            FingerprintSource(
                relative_path="policy.md",
                content=content,
            ),
        ),
        chunking=ChunkingConfig(),
        embedding_model="text-embedding-3-small",
        embedding_dimensions=1536,
        answer_model="gpt-6-luna",
        prompts=(
            PromptFingerprint(
                name="answer",
                version="1",
                content_hash=_hash("prompt"),
            ),
        ),
    )


async def test_identical_active_fingerprint_records_noop_without_new_generation(
    database: Database,
) -> None:
    """Reuse the active generation and persist a no-op run for an exact repeat."""
    inputs = _inputs()
    fingerprint = build_generation_fingerprints(inputs).generation

    async with UnitOfWork(database.sessions) as work:
        corpus = await work.corpora.create(f"noop-{uuid4()}")
        generation = await work.generations.create(
            corpus.id,
            fingerprint,
            f"collection-{uuid4()}",
        )
        scope = GenerationScope(
            corpus_id=corpus.id,
            generation_id=generation.id,
        )
        await work.generations.mark_validated(scope)
        await work.generations.publish(scope)
        await work.commit()

    preflight = IngestionPreflight(lambda: UnitOfWork(database.sessions))
    result = await preflight.evaluate(corpus.id, inputs)

    assert result.decision is IngestionDecision.NO_OP
    assert result.active_generation_id == generation.id
    assert result.run is not None
    assert result.run.status == "no_op"
    assert result.run.generation_id == generation.id
    assert isinstance(result.run.metrics, dict)
    assert result.run.metrics["reason"] == "active_fingerprint_match"

    async with database.engine.connect() as connection:
        generation_count = await connection.scalar(
            select(func.count())
            .select_from(generations)
            .where(generations.c.corpus_id == corpus.id)
        )

    assert generation_count == 1


async def test_changed_fingerprint_requires_build_without_recording_noop(
    database: Database,
) -> None:
    """Continue ingestion when exact corpus bytes no longer match the active generation."""
    active_inputs = _inputs()
    fingerprint = build_generation_fingerprints(active_inputs).generation

    async with UnitOfWork(database.sessions) as work:
        corpus = await work.corpora.create(f"build-{uuid4()}")
        generation = await work.generations.create(
            corpus.id,
            fingerprint,
            f"collection-{uuid4()}",
        )
        scope = GenerationScope(
            corpus_id=corpus.id,
            generation_id=generation.id,
        )
        await work.generations.mark_validated(scope)
        await work.generations.publish(scope)
        await work.commit()

    preflight = IngestionPreflight(lambda: UnitOfWork(database.sessions))
    result = await preflight.evaluate(corpus.id, _inputs(b"changed corpus bytes"))

    assert result.decision is IngestionDecision.BUILD
    assert result.run is None
    assert result.active_generation_id == generation.id


async def test_retired_matching_fingerprint_requests_reactivate(
    database: Database,
) -> None:
    """Returning to a prior fingerprint reactivates instead of inserting a duplicate."""
    from app.domain.enums import GenerationStatus

    original = _inputs()
    fingerprint = build_generation_fingerprints(original).generation
    changed = _inputs(b"replacement corpus")

    async with UnitOfWork(database.sessions) as work:
        corpus = await work.corpora.create(f"reactivate-{uuid4()}")
        first = await work.generations.create(
            corpus.id,
            fingerprint,
            f"collection-{uuid4()}",
        )
        first_scope = GenerationScope(corpus_id=corpus.id, generation_id=first.id)
        await work.generations.mark_validated(first_scope)
        await work.generations.publish(first_scope)
        second = await work.generations.create(
            corpus.id,
            build_generation_fingerprints(changed).generation,
            f"collection-{uuid4()}",
        )
        second_scope = GenerationScope(corpus_id=corpus.id, generation_id=second.id)
        await work.generations.mark_validated(second_scope)
        await work.generations.publish(second_scope)
        await work.commit()

    async with UnitOfWork(database.sessions) as work:
        retired = await work.generations.get(first_scope)
        assert retired.status is GenerationStatus.RETIRED

    preflight = IngestionPreflight(lambda: UnitOfWork(database.sessions))
    result = await preflight.evaluate(corpus.id, original)

    assert result.decision is IngestionDecision.REACTIVATE
    assert result.active_generation_id == first.id
    assert result.run is None
