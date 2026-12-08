"""Retain deterministic chunks without leaking generation boundaries."""

import hashlib
from collections.abc import Sequence
from uuid import UUID

import sqlalchemy as sa

from app.domain.models import Chunk, GenerationScope
from app.repositories.base import Repository, mapped
from app.repositories.tables import chunks
from app.texts.storage import INVALID_SOURCE


class ChunkRepository(Repository):
    """Use source-scoped DTOs for storage and exact evidence reconstruction."""

    async def add(self, chunk: Chunk) -> Chunk:
        """Verify the canonical text hash while the database checks source spans."""
        if hashlib.sha256(chunk.text.encode("utf-8")).hexdigest() != chunk.content_hash:
            raise ValueError(INVALID_SOURCE)
        result = await self._session.execute(
            sa.insert(chunks).values(**chunk.model_dump(exclude={"created_at"})).returning(chunks)
        )
        return mapped(Chunk, result.mappings().one())

    async def get(self, scope: GenerationScope, chunk_id: UUID) -> Chunk:
        """Reject an evidence identifier belonging to a foreign generation."""
        result = await self._session.execute(
            sa.select(chunks).where(
                chunks.c.corpus_id == scope.corpus_id,
                chunks.c.generation_id == scope.generation_id,
                chunks.c.id == chunk_id,
            )
        )
        return mapped(Chunk, result.mappings().one_or_none())

    async def get_many(
        self,
        scope: GenerationScope,
        chunk_ids: Sequence[UUID],
    ) -> dict[UUID, Chunk]:
        """Load a bounded set of scoped chunks keyed by identifier."""
        unique_ids = tuple(dict.fromkeys(chunk_ids))
        if not unique_ids:
            return {}
        result = await self._session.execute(
            sa.select(chunks).where(
                chunks.c.corpus_id == scope.corpus_id,
                chunks.c.generation_id == scope.generation_id,
                chunks.c.id.in_(unique_ids),
            )
        )
        return {row.id: mapped(Chunk, row) for row in result.mappings()}

    async def list_for_section(
        self,
        scope: GenerationScope,
        section_id: UUID,
        *,
        after_id: UUID | None = None,
        limit: int = 100,
    ) -> list[Chunk]:
        """Read a bounded ordered section page without accepting SQL from callers."""
        statement = sa.select(chunks).where(
            chunks.c.corpus_id == scope.corpus_id,
            chunks.c.generation_id == scope.generation_id,
            chunks.c.section_id == section_id,
        )
        if after_id is not None:
            statement = statement.where(chunks.c.id > after_id)
        result = await self._session.execute(
            statement.order_by(chunks.c.id).limit(max(1, min(limit, 100)))
        )
        return [mapped(Chunk, row) for row in result.mappings()]

    async def count_kind(self, scope: GenerationScope, kind: str) -> int:
        """Count scoped chunks of one kind for index verification."""
        result = await self._session.execute(
            sa.select(sa.func.count())
            .select_from(chunks)
            .where(
                chunks.c.corpus_id == scope.corpus_id,
                chunks.c.generation_id == scope.generation_id,
                chunks.c.kind == kind,
            )
        )
        return int(result.scalar_one())
