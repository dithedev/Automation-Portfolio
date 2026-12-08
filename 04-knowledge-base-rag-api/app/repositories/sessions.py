"""Authenticate opaque sessions by hash and enforce bounded retention."""

from uuid import UUID

import sqlalchemy as sa

from app.domain.models import Session
from app.repositories.base import Repository, mapped
from app.repositories.tables import sessions

SESSION_COLUMNS = tuple(column for column in sessions.c if column.name != "token_hash")


class SessionRepository(Repository):
    """Scope client-visible operations and keep plaintext tokens outside storage."""

    async def create(self, client_id: str, token_hash: str) -> Session:
        """Create a session using database-clock idle and absolute expiry defaults."""
        result = await self._session.execute(
            sa.insert(sessions)
            .values(client_id=client_id, token_hash=token_hash)
            .returning(*SESSION_COLUMNS)
        )
        return mapped(Session, result.mappings().one())

    async def authenticate(self, client_id: str, token_hash: str) -> Session:
        """Reject foreign, idle-expired, and absolute-expired session tokens."""
        result = await self._session.execute(
            sa.select(*SESSION_COLUMNS).where(
                sessions.c.client_id == client_id,
                sessions.c.token_hash == token_hash,
                sessions.c.idle_expires_at > sa.func.now(),
                sessions.c.absolute_expires_at > sa.func.now(),
            )
        )
        return mapped(Session, result.mappings().one_or_none())

    async def lock(self, session_id: UUID, client_id: str) -> Session:
        """Serialize conversation state changes using a bounded row-lock wait."""
        result = await self._session.execute(
            sa.select(*SESSION_COLUMNS)
            .where(
                sessions.c.id == session_id,
                sessions.c.client_id == client_id,
                sessions.c.idle_expires_at > sa.func.now(),
                sessions.c.absolute_expires_at > sa.func.now(),
            )
            .with_for_update()
        )
        return mapped(Session, result.mappings().one_or_none())

    async def delete(self, session_id: UUID, client_id: str) -> bool:
        """Delete one owned session and cascade its messages, turns, and summaries."""
        result = await self._session.execute(
            sa.delete(sessions)
            .where(sessions.c.id == session_id, sessions.c.client_id == client_id)
            .returning(sessions.c.id)
        )
        return result.scalar_one_or_none() is not None

    async def purge_expired(self, limit: int = 100) -> int:
        """Delete a bounded batch while skipping rows held by active transactions."""
        expired = (
            sa.select(sessions.c.id)
            .where(
                sa.or_(
                    sessions.c.idle_expires_at <= sa.func.now(),
                    sessions.c.absolute_expires_at <= sa.func.now(),
                )
            )
            .order_by(sessions.c.id)
            .limit(max(1, min(limit, 1000)))
            .with_for_update(skip_locked=True)
        )
        result = await self._session.execute(
            sa.delete(sessions).where(sessions.c.id.in_(expired)).returning(sessions.c.id)
        )
        return len(result.all())
