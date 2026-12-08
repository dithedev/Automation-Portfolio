"""Decide whether ingestion can safely stop before provider and index calls."""

from collections.abc import Callable
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.constants import NO_OP_REASON_ACTIVE_FINGERPRINT_MATCH
from app.domain.enums import GenerationStatus
from app.domain.models import GenerationScope, IngestionRun
from app.indexing.fingerprints import (
    GenerationFingerprintInput,
    GenerationFingerprints,
    build_generation_fingerprints,
)
from app.repositories.unit_of_work import UnitOfWork


class IngestionDecision(StrEnum):
    """Describe whether the caller must build, no-op, or reactivate a match."""

    BUILD = "build"
    NO_OP = "no_op"
    REACTIVATE = "reactivate"


class IngestionPreflightResult(BaseModel):
    """Return the deterministic decision and any persisted no-op run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    decision: IngestionDecision
    fingerprints: GenerationFingerprints
    active_generation_id: UUID | None
    run: IngestionRun | None


class IngestionPreflight:
    """Compare with the locked active generation before any expensive work starts."""

    def __init__(self, work_factory: Callable[[], UnitOfWork]) -> None:
        """Retain a transaction factory without opening a database connection."""
        self._work_factory = work_factory

    async def evaluate(
        self,
        corpus_id: UUID,
        inputs: GenerationFingerprintInput,
    ) -> IngestionPreflightResult:
        """Record a no-op for an exact active match or instruct the caller to build."""
        fingerprints = build_generation_fingerprints(inputs)

        async with self._work_factory() as work:
            active = await work.generations.get_active(corpus_id)
            existing = await work.generations.get_by_fingerprint(corpus_id, fingerprints.generation)

            if active is not None and active.fingerprint == fingerprints.generation:
                run = await work.ingestion_runs.start(corpus_id, active.id)
                finished = await work.ingestion_runs.finish(
                    corpus_id,
                    run.id,
                    {
                        "decision": IngestionDecision.NO_OP.value,
                        "embedding_inputs": 0,
                        "fingerprints": fingerprints.model_dump(mode="json"),
                        "provider_calls": 0,
                        "reason": NO_OP_REASON_ACTIVE_FINGERPRINT_MATCH,
                    },
                    no_op=True,
                )
                await work.commit()
                return IngestionPreflightResult(
                    decision=IngestionDecision.NO_OP,
                    fingerprints=fingerprints,
                    active_generation_id=active.id,
                    run=finished,
                )

            # Same fingerprint may remain from a failed/interrupted build; the unique
            # constraint blocks a second INSERT, so remove the non-active leftover.
            if existing is not None and existing.status in {
                GenerationStatus.FAILED,
                GenerationStatus.BUILDING,
            }:
                await work.generations.delete(
                    GenerationScope(corpus_id=corpus_id, generation_id=existing.id)
                )
                await work.commit()
                existing = None

            # Returning to a previously published fingerprint: reactivate instead of
            # inserting a duplicate row (uq_generations_corpus_id_fingerprint).
            if existing is not None and existing.status is GenerationStatus.RETIRED:
                return IngestionPreflightResult(
                    decision=IngestionDecision.REACTIVATE,
                    fingerprints=fingerprints,
                    active_generation_id=existing.id,
                    run=None,
                )

            return IngestionPreflightResult(
                decision=IngestionDecision.BUILD,
                fingerprints=fingerprints,
                active_generation_id=active.id if active is not None else None,
                run=None,
            )
