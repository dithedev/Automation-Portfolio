"""Coordinate cross-store generation publication and verify the visible result."""

from collections.abc import Callable

from app.domain.enums import GenerationStatus
from app.domain.models import Generation, GenerationScope
from app.indexing.errors import IndexGenerationMismatch
from app.repositories.qdrant import QdrantIndexRepository
from app.repositories.unit_of_work import UnitOfWork
from app.texts.indexing import INDEX_GENERATION_MISMATCH


class PublicationCoordinator:
    """Publish Qdrant first, commit PostgreSQL second, then fail closed on mismatch."""

    def __init__(
        self,
        work_factory: Callable[[], UnitOfWork],
        index: QdrantIndexRepository,
        *,
        active_alias: str,
    ) -> None:
        """Retain storage boundaries and the configured public alias."""
        self._work_factory = work_factory
        self._index = index
        self._active_alias = active_alias

    async def publish(self, scope: GenerationScope) -> Generation:
        """Serialize publication, activate Qdrant, commit the DB pointer, and verify."""
        async with self._work_factory() as work:
            candidate = await work.generations.prepare_publication(scope)
            await self._index.switch_alias(self._active_alias, candidate.collection_name)
            published = await work.generations.publish(scope)
            await work.commit()

        await self.check_consistency(scope)
        return published

    async def reactivate(self, scope: GenerationScope) -> Generation:
        """Re-point alias and DB to a retired generation that still matches the corpus."""
        async with self._work_factory() as work:
            candidate = await work.generations.get(scope)
            if candidate.status is not GenerationStatus.RETIRED:
                from app.domain.errors import StorageConflict
                from app.texts.storage import STATE_CONFLICT

                raise StorageConflict(STATE_CONFLICT)
            await self._index.switch_alias(self._active_alias, candidate.collection_name)
            published = await work.generations.reactivate(scope)
            await work.commit()

        await self.check_consistency(scope)
        return published

    async def check_consistency(self, scope: GenerationScope) -> None:
        """Require the alias, DB pointer, status, and collection name to agree."""
        async with self._work_factory() as work:
            corpus = await work.corpora.get(scope.corpus_id)
            generation = await work.generations.get(scope)
        alias_target = await self._index.get_alias_target(self._active_alias)
        if (
            corpus.active_generation_id != scope.generation_id
            or generation.status is not GenerationStatus.PUBLISHED
            or alias_target != generation.collection_name
        ):
            raise IndexGenerationMismatch(INDEX_GENERATION_MISMATCH)
