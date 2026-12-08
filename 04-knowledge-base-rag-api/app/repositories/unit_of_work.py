"""Provide one explicit transaction shared by all PostgreSQL repositories."""

from types import TracebackType

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.repositories.chunks import ChunkRepository
from app.repositories.corpora import CorpusRepository
from app.repositories.documents import DocumentRepository
from app.repositories.embedding_cache import EmbeddingCacheRepository
from app.repositories.generations import GenerationRepository
from app.repositories.idempotency import IdempotencyRepository
from app.repositories.messages import MessageRepository
from app.repositories.runs import (
    EvaluationRunRepository,
    IngestionRunRepository,
    PromptVersionRepository,
)
from app.repositories.sessions import SessionRepository
from app.repositories.summaries import SummaryRepository
from app.texts.storage import UOW_REUSED


class UnitOfWork:
    """Commit only when requested; roll back unfinished work on every exit path."""

    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        """Keep a session factory without allocating a connection before entry."""
        self._factory = factory
        self._entered = False

    async def __aenter__(self) -> "UnitOfWork":
        """Create transaction-local repositories without opening nested transactions."""
        if self._entered:
            raise RuntimeError(UOW_REUSED)
        self._entered = True
        self._session = self._factory()
        await self._session.begin()
        self.corpora = CorpusRepository(self._session)
        self.generations = GenerationRepository(self._session)
        self.documents = DocumentRepository(self._session)
        self.chunks = ChunkRepository(self._session)
        self.embedding_cache = EmbeddingCacheRepository(self._session)
        self.sessions = SessionRepository(self._session)
        self.messages = MessageRepository(self._session)
        self.summaries = SummaryRepository(self._session)
        self.idempotency = IdempotencyRepository(self._session)
        self.ingestion_runs = IngestionRunRepository(self._session)
        self.prompt_versions = PromptVersionRepository(self._session)
        self.evaluation_runs = EvaluationRunRepository(self._session)
        return self

    async def commit(self) -> None:
        """Commit all repositories atomically; propagate failures for caller handling."""
        await self._session.commit()

    async def rollback(self) -> None:
        """Explicitly discard pending writes from every repository in this unit."""
        await self._session.rollback()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Roll back uncommitted work and always return the connection to its pool."""
        try:
            await self._session.rollback()
        finally:
            await self._session.close()
