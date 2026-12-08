"""Persist validated summary versions while preserving the complete raw transcript."""

from uuid import UUID

import sqlalchemy as sa
from pydantic import JsonValue

from app.domain.errors import StorageConflict
from app.domain.models import Summary
from app.repositories.base import Repository, mapped
from app.repositories.sessions import SessionRepository
from app.repositories.tables import conversation_summaries, turns
from app.texts.storage import STATE_CONFLICT


class SummaryRepository(Repository):
    """Serialize summary versions; semantic provenance validation belongs to services."""

    async def latest(self, session_id: UUID, client_id: str) -> Summary | None:
        """Read the latest retained summary for a live owned session."""
        await SessionRepository(self._session).lock(session_id, client_id)
        return await self._latest(session_id)

    async def _latest(self, session_id: UUID) -> Summary | None:
        """Read the latest summary after the caller has acquired its session lock."""
        result = await self._session.execute(
            sa.select(conversation_summaries)
            .where(conversation_summaries.c.session_id == session_id)
            .order_by(conversation_summaries.c.version.desc())
            .limit(1)
        )
        row = result.mappings().one_or_none()
        return mapped(Summary, row) if row is not None else None

    async def add_validated(
        self,
        session_id: UUID,
        client_id: str,
        covered_through_sequence: int,
        schema_version: str,
        content: JsonValue,
    ) -> Summary:
        """Append a service-validated summary with monotonically increasing coverage."""
        await SessionRepository(self._session).lock(session_id, client_id)
        previous = await self._latest(session_id)
        completed = await self._session.scalar(
            sa.select(turns.c.id).where(
                turns.c.session_id == session_id,
                turns.c.sequence == covered_through_sequence,
                turns.c.status == "completed",
            )
        )
        if completed is None or (
            previous is not None and previous.covered_through_sequence >= covered_through_sequence
        ):
            raise StorageConflict(STATE_CONFLICT)
        result = await self._session.execute(
            sa.insert(conversation_summaries)
            .values(
                session_id=session_id,
                version=previous.version + 1 if previous else 1,
                covered_through_sequence=covered_through_sequence,
                schema_version=schema_version,
                content=content,
            )
            .returning(conversation_summaries)
        )
        return mapped(Summary, result.mappings().one())

    async def rebuild_validated(
        self,
        session_id: UUID,
        client_id: str,
        covered_through_sequence: int,
        schema_version: str,
        content: JsonValue,
    ) -> Summary:
        """Append a maintenance rebuild; equal coverage is allowed, decrease is not."""
        await SessionRepository(self._session).lock(session_id, client_id)
        previous = await self._latest(session_id)
        completed = await self._session.scalar(
            sa.select(turns.c.id).where(
                turns.c.session_id == session_id,
                turns.c.sequence == covered_through_sequence,
                turns.c.status == "completed",
            )
        )
        if completed is None or (
            previous is not None and previous.covered_through_sequence > covered_through_sequence
        ):
            raise StorageConflict(STATE_CONFLICT)
        result = await self._session.execute(
            sa.insert(conversation_summaries)
            .values(
                session_id=session_id,
                version=previous.version + 1 if previous else 1,
                covered_through_sequence=covered_through_sequence,
                schema_version=schema_version,
                content=content,
            )
            .returning(conversation_summaries)
        )
        return mapped(Summary, result.mappings().one())
