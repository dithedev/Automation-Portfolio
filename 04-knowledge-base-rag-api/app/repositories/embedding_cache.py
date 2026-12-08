"""Persist validated dense embeddings independently of index generations."""

from collections.abc import Mapping, Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.errors import StorageConflict
from app.domain.models import EmbeddingCacheEntry, EmbeddingCacheValue
from app.indexing.models import DenseEmbedding
from app.repositories.base import Repository, mapped
from app.repositories.tables import embedding_cache
from app.texts.indexing import EMBEDDING_CACHE_CONFLICT


class EmbeddingCacheRepository(Repository):
    """Read and insert exact cache keys inside a caller-owned transaction."""

    async def get_many(
        self,
        *,
        model: str,
        dimensions: int,
        input_hashes: Sequence[str],
    ) -> dict[str, EmbeddingCacheEntry]:
        """Return matching rows without treating ordinary cache misses as errors."""
        unique_hashes = tuple(dict.fromkeys(input_hashes))
        if not unique_hashes:
            return {}

        result = await self._session.execute(
            sa.select(embedding_cache).where(
                embedding_cache.c.model == model,
                embedding_cache.c.dimensions == dimensions,
                embedding_cache.c.input_hash.in_(unique_hashes),
            )
        )
        entries = [mapped(EmbeddingCacheEntry, row) for row in result.mappings()]
        return {entry.input_hash: entry for entry in entries}

    async def put_many(
        self,
        values: Sequence[EmbeddingCacheValue],
    ) -> None:
        """Insert missing keys and reject incompatible values already stored."""
        if not values:
            return

        first = values[0]
        if any(
            value.model != first.model or value.dimensions != first.dimensions for value in values
        ):
            raise StorageConflict(EMBEDDING_CACHE_CONFLICT)

        await self._session.execute(
            insert(embedding_cache)
            .values([value.model_dump() for value in values])
            .on_conflict_do_nothing(
                index_elements=(
                    embedding_cache.c.model,
                    embedding_cache.c.dimensions,
                    embedding_cache.c.input_hash,
                )
            )
        )
        stored = await self.get_many(
            model=first.model,
            dimensions=first.dimensions,
            input_hashes=[value.input_hash for value in values],
        )

        if any(
            value.input_hash not in stored or stored[value.input_hash].vector != value.vector
            for value in values
        ):
            raise StorageConflict(EMBEDDING_CACHE_CONFLICT)


class PostgresEmbeddingCache:
    """Open short cache-only transactions around repository operations."""

    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        """Retain a session factory without opening a database connection."""
        self._factory = factory

    async def get_many(
        self,
        *,
        model: str,
        dimensions: int,
        input_hashes: Sequence[str],
    ) -> Mapping[str, tuple[float, ...]]:
        """Read cached vectors and release the transaction before provider calls."""
        async with self._factory() as session, session.begin():
            entries = await EmbeddingCacheRepository(session).get_many(
                model=model,
                dimensions=dimensions,
                input_hashes=input_hashes,
            )
        return {input_hash: entry.vector for input_hash, entry in entries.items()}

    async def put_many(
        self,
        *,
        model: str,
        dimensions: int,
        embeddings: Sequence[DenseEmbedding],
    ) -> None:
        """Commit validated provider results in one bounded transaction."""
        values = tuple(
            EmbeddingCacheValue(
                model=model,
                dimensions=dimensions,
                input_hash=embedding.input_hash,
                vector=embedding.vector,
            )
            for embedding in embeddings
        )
        async with self._factory() as session, session.begin():
            await EmbeddingCacheRepository(session).put_many(values)
