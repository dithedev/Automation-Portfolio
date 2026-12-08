"""Persist ingestion and evaluation provenance apart from indexed product sources."""

from uuid import UUID

import sqlalchemy as sa
from pydantic import JsonValue

from app.domain.errors import StorageConflict
from app.domain.models import EvaluationRun, GenerationScope, IngestionRun, PromptVersion
from app.repositories.base import Repository, mapped
from app.repositories.tables import evaluation_runs, ingestion_runs, prompt_versions
from app.texts.storage import STATE_CONFLICT


class IngestionRunRepository(Repository):
    """Store build progress in the caller's transaction without changing publication."""

    async def start(self, corpus_id: UUID, generation_id: UUID | None) -> IngestionRun:
        """Record the beginning of a build or no-op fingerprint check."""
        result = await self._session.execute(
            sa.insert(ingestion_runs)
            .values(corpus_id=corpus_id, generation_id=generation_id, status="running")
            .returning(ingestion_runs)
        )
        return mapped(IngestionRun, result.mappings().one())

    async def finish(
        self,
        corpus_id: UUID,
        run_id: UUID,
        metrics: JsonValue,
        *,
        failed: bool = False,
        no_op: bool = False,
    ) -> IngestionRun:
        """Close one running ingestion record using a compare-and-set update."""
        result = await self._session.execute(
            sa.update(ingestion_runs)
            .where(
                ingestion_runs.c.corpus_id == corpus_id,
                ingestion_runs.c.id == run_id,
                ingestion_runs.c.status == "running",
            )
            .values(
                status="failed" if failed else ("no_op" if no_op else "completed"),
                metrics=metrics,
                finished_at=sa.func.now(),
            )
            .returning(ingestion_runs)
        )
        row = result.mappings().one_or_none()
        if row is None:
            raise StorageConflict(STATE_CONFLICT)
        return mapped(IngestionRun, row)


class PromptVersionRepository(Repository):
    """Register immutable prompt identities for later generation fingerprints."""

    async def add(self, name: str, version: str, content_hash: str) -> PromptVersion:
        """Reject duplicate names and versions rather than overwriting provenance."""
        result = await self._session.execute(
            sa.insert(prompt_versions)
            .values(name=name, version=version, content_hash=content_hash)
            .returning(prompt_versions)
        )
        return mapped(PromptVersion, result.mappings().one())


class EvaluationRunRepository(Repository):
    """Store benchmark provenance without exposing gold information to retrieval."""

    async def add(
        self,
        scope: GenerationScope,
        dataset_hash: str,
        configuration: JsonValue,
        metrics: JsonValue,
    ) -> EvaluationRun:
        """Persist an evaluation attached to exactly one corpus generation."""
        result = await self._session.execute(
            sa.insert(evaluation_runs)
            .values(
                **scope.model_dump(),
                dataset_hash=dataset_hash,
                configuration=configuration,
                metrics=metrics,
            )
            .returning(evaluation_runs)
        )
        return mapped(EvaluationRun, result.mappings().one())

    async def get(self, scope: GenerationScope, run_id: UUID) -> EvaluationRun:
        """Read benchmark metadata only inside its explicit generation scope."""
        result = await self._session.execute(
            sa.select(evaluation_runs).where(
                evaluation_runs.c.corpus_id == scope.corpus_id,
                evaluation_runs.c.generation_id == scope.generation_id,
                evaluation_runs.c.id == run_id,
            )
        )
        return mapped(EvaluationRun, result.mappings().one_or_none())
