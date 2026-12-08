"""Retain exact source material and expose bounded generation-scoped reads."""

import hashlib
from uuid import UUID

import sqlalchemy as sa

from app.domain.models import Document, GenerationScope, Section
from app.repositories.base import Repository, mapped
from app.repositories.tables import generation_documents, sections
from app.texts.storage import INVALID_SOURCE


class DocumentRepository(Repository):
    """Write build sources and return DTOs without exposing SQLAlchemy objects."""

    async def add(self, document: Document) -> Document:
        """Reject a raw source hash mismatch before writing a retained version."""
        if hashlib.sha256(document.raw_bytes).hexdigest() != document.content_hash:
            raise ValueError(INVALID_SOURCE)
        values = document.model_dump(exclude={"created_at"})
        result = await self._session.execute(
            sa.insert(generation_documents).values(**values).returning(generation_documents)
        )
        return mapped(Document, result.mappings().one())

    async def add_section(self, section: Section) -> Section:
        """Store a section; database constraints enforce document and span scope."""
        result = await self._session.execute(
            sa.insert(sections).values(**section.model_dump()).returning(sections)
        )
        return mapped(Section, result.mappings().one())

    async def get(self, scope: GenerationScope, document_row_id: UUID) -> Document:
        """Read one retained source only within the explicit generation scope."""
        result = await self._session.execute(
            sa.select(generation_documents).where(
                generation_documents.c.corpus_id == scope.corpus_id,
                generation_documents.c.generation_id == scope.generation_id,
                generation_documents.c.id == document_row_id,
            )
        )
        return mapped(Document, result.mappings().one_or_none())

    async def get_many(
        self,
        scope: GenerationScope,
        document_row_ids: list[UUID] | tuple[UUID, ...],
    ) -> dict[UUID, Document]:
        """Read retained sources by row id within the explicit generation scope."""
        ids = list(dict.fromkeys(document_row_ids))
        if not ids:
            return {}
        result = await self._session.execute(
            sa.select(generation_documents).where(
                generation_documents.c.corpus_id == scope.corpus_id,
                generation_documents.c.generation_id == scope.generation_id,
                generation_documents.c.id.in_(ids),
            )
        )
        return {row["id"]: mapped(Document, row) for row in result.mappings()}

    async def get_by_document_id(
        self,
        scope: GenerationScope,
        document_id: str,
    ) -> Document | None:
        """Read one retained source by its public document identifier."""
        result = await self._session.execute(
            sa.select(generation_documents).where(
                generation_documents.c.corpus_id == scope.corpus_id,
                generation_documents.c.generation_id == scope.generation_id,
                generation_documents.c.document_id == document_id,
            )
        )
        return mapped(Document, result.mappings().one_or_none())

    async def list_page(
        self, scope: GenerationScope, *, after_id: UUID | None = None, limit: int = 50
    ) -> list[Document]:
        """Use bounded keyset pagination to avoid unbounded source reads."""
        statement = sa.select(generation_documents).where(
            generation_documents.c.corpus_id == scope.corpus_id,
            generation_documents.c.generation_id == scope.generation_id,
        )
        if after_id is not None:
            statement = statement.where(generation_documents.c.id > after_id)
        result = await self._session.execute(
            statement.order_by(generation_documents.c.id).limit(max(1, min(limit, 100)))
        )
        return [mapped(Document, row) for row in result.mappings()]
