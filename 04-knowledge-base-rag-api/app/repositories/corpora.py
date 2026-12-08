"""Store corpus identity and read the single authoritative generation pointer."""

from uuid import UUID

import sqlalchemy as sa

from app.domain.models import Corpus
from app.repositories.base import Repository, mapped
from app.repositories.tables import corpora


class CorpusRepository(Repository):
    """Expose corpus operations without allowing callers to write active pointers."""

    async def create(self, name: str) -> Corpus:
        """Insert a corpus in the current transaction with no active generation."""
        result = await self._session.execute(
            sa.insert(corpora).values(name=name).returning(corpora)
        )
        return mapped(Corpus, result.mappings().one())

    async def get(self, corpus_id: UUID) -> Corpus:
        """Read one corpus including the authoritative PostgreSQL pointer."""
        result = await self._session.execute(sa.select(corpora).where(corpora.c.id == corpus_id))
        return mapped(Corpus, result.mappings().one_or_none())

    async def get_by_name(self, name: str) -> Corpus | None:
        """Locate a corpus by its unique display name without creating one."""
        result = await self._session.execute(sa.select(corpora).where(corpora.c.name == name))
        row = result.mappings().one_or_none()
        return mapped(Corpus, row) if row is not None else None
