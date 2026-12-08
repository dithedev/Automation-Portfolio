"""Append exact messages and read bounded ordered transcript pages."""

from uuid import UUID

import sqlalchemy as sa

from app.domain.enums import MessageRole
from app.domain.models import Message
from app.repositories.base import Repository, mapped
from app.repositories.sessions import SessionRepository
from app.repositories.tables import messages, turns


class MessageRepository(Repository):
    """Require a live client scope even for exact history-message retrieval."""

    async def append(
        self, session_id: UUID, client_id: str, turn_id: UUID, role: MessageRole, content: str
    ) -> Message:
        """Append to an owned pending turn; triggers prohibit later transcript editing."""
        await SessionRepository(self._session).lock(session_id, client_id)
        result = await self._session.execute(
            sa.insert(messages)
            .values(session_id=session_id, turn_id=turn_id, role=role.value, content=content)
            .returning(messages)
        )
        return mapped(Message, result.mappings().one())

    async def get(self, session_id: UUID, client_id: str, message_id: UUID) -> Message:
        """Return original history text only inside the authenticated session scope."""
        await SessionRepository(self._session).lock(session_id, client_id)
        result = await self._session.execute(
            sa.select(messages).where(
                messages.c.session_id == session_id, messages.c.id == message_id
            )
        )
        return mapped(Message, result.mappings().one_or_none())

    async def count_completed(self, session_id: UUID, client_id: str) -> int:
        """Count completed turns in an owned live session."""
        await SessionRepository(self._session).lock(session_id, client_id)
        result = await self._session.scalar(
            sa.select(sa.func.count())
            .select_from(turns)
            .where(turns.c.session_id == session_id, turns.c.status == "completed")
        )
        return int(result or 0)

    async def max_completed_sequence(self, session_id: UUID, client_id: str) -> int:
        """Return the highest completed turn sequence, or zero when empty."""
        await SessionRepository(self._session).lock(session_id, client_id)
        result = await self._session.scalar(
            sa.select(sa.func.max(turns.c.sequence)).where(
                turns.c.session_id == session_id,
                turns.c.status == "completed",
            )
        )
        return int(result or 0)

    async def list_completed(
        self, session_id: UUID, client_id: str, *, after_sequence: int = 0, limit_turns: int = 6
    ) -> list[Message]:
        """Read complete turns in sequence with user text before assistant output."""
        await SessionRepository(self._session).lock(session_id, client_id)
        selected = (
            sa.select(turns.c.id, turns.c.sequence)
            .where(
                turns.c.session_id == session_id,
                turns.c.status == "completed",
                turns.c.sequence > after_sequence,
            )
            .order_by(turns.c.sequence)
            .limit(max(1, min(limit_turns, 100)))
            .subquery()
        )
        result = await self._session.execute(
            sa.select(messages)
            .join(selected, selected.c.id == messages.c.turn_id)
            .where(messages.c.session_id == session_id)
            .order_by(selected.c.sequence, sa.case((messages.c.role == "user", 0), else_=1))
        )
        return [mapped(Message, row) for row in result.mappings()]

    async def list_user_messages(
        self,
        session_id: UUID,
        client_id: str,
        *,
        through_sequence: int | None = None,
        after_sequence: int = 0,
    ) -> list[Message]:
        """Return original user messages for summarization or rebuild."""
        await SessionRepository(self._session).lock(session_id, client_id)
        statement = (
            sa.select(messages)
            .join(turns, turns.c.id == messages.c.turn_id)
            .where(
                messages.c.session_id == session_id,
                messages.c.role == "user",
                turns.c.status == "completed",
                turns.c.sequence > after_sequence,
            )
        )
        if through_sequence is not None:
            statement = statement.where(turns.c.sequence <= through_sequence)
        result = await self._session.execute(
            statement.order_by(turns.c.sequence, messages.c.created_at)
        )
        return [mapped(Message, row) for row in result.mappings()]
