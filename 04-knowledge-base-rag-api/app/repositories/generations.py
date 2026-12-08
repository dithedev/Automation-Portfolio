"""Control generation transitions while serializing publication per corpus."""

from uuid import UUID

import sqlalchemy as sa

from app.domain.enums import GenerationStatus
from app.domain.errors import StorageConflict
from app.domain.models import Corpus, Generation, GenerationScope
from app.repositories.base import Repository, mapped
from app.repositories.tables import corpora, generations
from app.texts.storage import STATE_CONFLICT


class GenerationRepository(Repository):
    """Scope every generation access and lock publication until transaction end."""

    async def create(
        self,
        corpus_id: UUID,
        fingerprint: str,
        collection_name: str,
        *,
        generation_id: UUID | None = None,
    ) -> Generation:
        """Create a build candidate; fingerprint uniqueness rejects duplicate builds."""
        values: dict[str, object] = {
            "corpus_id": corpus_id,
            "fingerprint": fingerprint,
            "collection_name": collection_name,
        }
        if generation_id is not None:
            values["id"] = generation_id
        result = await self._session.execute(
            sa.insert(generations).values(**values).returning(generations)
        )
        return mapped(Generation, result.mappings().one())

    async def get(self, scope: GenerationScope) -> Generation:
        """Read a generation only when it belongs to the supplied corpus."""
        result = await self._session.execute(
            sa.select(generations).where(
                generations.c.corpus_id == scope.corpus_id,
                generations.c.id == scope.generation_id,
            )
        )
        return mapped(Generation, result.mappings().one_or_none())

    async def get_active(self, corpus_id: UUID) -> Generation | None:
        """Lock a corpus and return its authoritative active generation, if configured."""
        result = await self._session.execute(
            sa.select(corpora).where(corpora.c.id == corpus_id).with_for_update()
        )
        corpus = mapped(Corpus, result.mappings().one_or_none())
        if corpus.active_generation_id is None:
            return None

        result = await self._session.execute(
            sa.select(generations).where(
                generations.c.corpus_id == corpus_id,
                generations.c.id == corpus.active_generation_id,
            )
        )
        return mapped(Generation, result.mappings().one_or_none())

    async def get_by_collection(
        self,
        corpus_id: UUID,
        collection_name: str,
    ) -> Generation | None:
        """Resolve one generation by its immutable Qdrant collection name."""
        result = await self._session.execute(
            sa.select(generations).where(
                generations.c.corpus_id == corpus_id,
                generations.c.collection_name == collection_name,
            )
        )
        row = result.mappings().one_or_none()
        return mapped(Generation, row) if row is not None else None

    async def get_by_fingerprint(
        self,
        corpus_id: UUID,
        fingerprint: str,
    ) -> Generation | None:
        """Resolve the single generation row for a corpus fingerprint, if any."""
        result = await self._session.execute(
            sa.select(generations).where(
                generations.c.corpus_id == corpus_id,
                generations.c.fingerprint == fingerprint,
            )
        )
        row = result.mappings().one_or_none()
        return mapped(Generation, row) if row is not None else None

    async def list_for_corpus(self, corpus_id: UUID) -> list[Generation]:
        """Return corpus generations newest-first for retention and inspection."""
        result = await self._session.execute(
            sa.select(generations)
            .where(generations.c.corpus_id == corpus_id)
            .order_by(
                generations.c.published_at.desc().nulls_last(),
                generations.c.created_at.desc(),
            )
        )
        return [mapped(Generation, row) for row in result.mappings()]

    async def delete(self, scope: GenerationScope) -> None:
        """Remove one non-active generation and cascade its retained sources."""
        result = await self._session.execute(
            sa.select(corpora).where(corpora.c.id == scope.corpus_id).with_for_update()
        )
        corpus = mapped(Corpus, result.mappings().one_or_none())
        if corpus is None:
            raise StorageConflict(STATE_CONFLICT)
        if corpus.active_generation_id == scope.generation_id:
            raise StorageConflict(STATE_CONFLICT)

        await self.get(scope)
        await self._session.execute(
            sa.delete(generations).where(
                generations.c.corpus_id == scope.corpus_id,
                generations.c.id == scope.generation_id,
            )
        )

    async def mark_validated(self, scope: GenerationScope) -> Generation:
        """Freeze a building candidate after an external validator has succeeded."""
        return await self._transition(
            scope,
            GenerationStatus.BUILDING,
            GenerationStatus.VALIDATED,
        )

    async def mark_failed(self, scope: GenerationScope) -> Generation:
        """Record a failed build without making it searchable or active."""
        return await self._transition(
            scope,
            GenerationStatus.BUILDING,
            GenerationStatus.FAILED,
        )

    async def prepare_publication(self, scope: GenerationScope) -> Generation:
        """Lock the corpus and require a validated candidate before external activation."""
        result = await self._session.execute(
            sa.select(corpora).where(corpora.c.id == scope.corpus_id).with_for_update()
        )
        if result.mappings().one_or_none() is None:
            raise StorageConflict(STATE_CONFLICT)

        candidate = await self.get(scope)
        if candidate.status != GenerationStatus.VALIDATED:
            raise StorageConflict(STATE_CONFLICT)

        return candidate

    async def reactivate(self, scope: GenerationScope) -> Generation:
        """Republish a retired generation and move the corpus active pointer to it."""
        result = await self._session.execute(
            sa.select(corpora).where(corpora.c.id == scope.corpus_id).with_for_update()
        )
        corpus = result.mappings().one_or_none()
        if corpus is None:
            raise StorageConflict(STATE_CONFLICT)

        candidate = await self.get(scope)
        if candidate.status != GenerationStatus.RETIRED:
            raise StorageConflict(STATE_CONFLICT)

        if corpus["active_generation_id"] is not None:
            await self._session.execute(
                sa.update(generations)
                .where(
                    generations.c.corpus_id == scope.corpus_id,
                    generations.c.id == corpus["active_generation_id"],
                )
                .values(status=GenerationStatus.RETIRED.value)
            )

        result = await self._session.execute(
            sa.update(generations)
            .where(
                generations.c.corpus_id == scope.corpus_id,
                generations.c.id == scope.generation_id,
                generations.c.status == GenerationStatus.RETIRED.value,
            )
            .values(status=GenerationStatus.PUBLISHED.value)
            .returning(generations)
        )
        row = result.mappings().one_or_none()
        if row is None:
            raise StorageConflict(STATE_CONFLICT)

        await self._session.execute(
            sa.update(corpora)
            .where(corpora.c.id == scope.corpus_id)
            .values(active_generation_id=scope.generation_id)
        )
        return mapped(Generation, row)

    async def _transition(
        self,
        scope: GenerationScope,
        before: GenerationStatus,
        after: GenerationStatus,
    ) -> Generation:
        """Use compare-and-set so stale writers cannot override a newer state."""
        result = await self._session.execute(
            sa.update(generations)
            .where(
                generations.c.corpus_id == scope.corpus_id,
                generations.c.id == scope.generation_id,
                generations.c.status == before.value,
            )
            .values(status=after.value)
            .returning(generations)
        )
        row = result.mappings().one_or_none()
        if row is None:
            raise StorageConflict(STATE_CONFLICT)
        return mapped(Generation, row)

    async def publish(self, scope: GenerationScope) -> Generation:
        """Atomically move the DB pointer; the ingestion service must coordinate Qdrant."""
        result = await self._session.execute(
            sa.select(corpora).where(corpora.c.id == scope.corpus_id).with_for_update()
        )
        corpus = result.mappings().one_or_none()
        if corpus is None:
            raise StorageConflict(STATE_CONFLICT)

        candidate = await self.get(scope)
        if candidate.status != GenerationStatus.VALIDATED:
            raise StorageConflict(STATE_CONFLICT)

        if corpus["active_generation_id"] is not None:
            await self._session.execute(
                sa.update(generations)
                .where(
                    generations.c.corpus_id == scope.corpus_id,
                    generations.c.id == corpus["active_generation_id"],
                )
                .values(status=GenerationStatus.RETIRED.value)
            )

        result = await self._session.execute(
            sa.update(generations)
            .where(
                generations.c.corpus_id == scope.corpus_id,
                generations.c.id == scope.generation_id,
                generations.c.status == GenerationStatus.VALIDATED.value,
            )
            .values(
                status=GenerationStatus.PUBLISHED.value,
                published_at=sa.func.now(),
            )
            .returning(generations)
        )
        row = result.mappings().one_or_none()
        if row is None:
            raise StorageConflict(STATE_CONFLICT)

        await self._session.execute(
            sa.update(corpora)
            .where(corpora.c.id == scope.corpus_id)
            .values(active_generation_id=scope.generation_id)
        )

        return mapped(Generation, row)
