"""Reserve sequenced turns and replay exact results without repeated provider calls."""

from uuid import UUID

import sqlalchemy as sa
from pydantic import JsonValue

from app.domain.enums import TurnStatus
from app.domain.errors import StorageConflict
from app.domain.models import GenerationScope, IdempotencyRecord, Turn
from app.repositories.base import Repository, mapped
from app.repositories.sessions import SessionRepository
from app.repositories.tables import idempotency_records, sessions, turns
from app.texts.storage import STATE_CONFLICT


class IdempotencyRepository(Repository):
    """Serialize short reservation transactions; never hold a DB lock over AI calls."""

    async def reserve(
        self,
        session_id: UUID,
        client_id: str,
        key: str,
        request_hash: str,
        expected_revision: int,
        scope: GenerationScope | None = None,
    ) -> Turn:
        """Replay completed identical input, reject collisions, or reserve one pending turn."""
        session = await SessionRepository(self._session).lock(session_id, client_id)
        result = await self._session.execute(
            sa.select(turns)
            .join(idempotency_records, idempotency_records.c.turn_id == turns.c.id)
            .where(
                idempotency_records.c.session_id == session_id,
                idempotency_records.c.client_id == client_id,
                idempotency_records.c.key == key,
            )
        )
        row = result.mappings().one_or_none()
        if row is not None:
            turn = mapped(Turn, row)
            if turn.request_hash == request_hash and turn.status == TurnStatus.COMPLETED:
                return turn
            raise StorageConflict(STATE_CONFLICT)
        if session.revision != expected_revision:
            raise StorageConflict(STATE_CONFLICT)
        pending = await self._session.scalar(
            sa.select(turns.c.id).where(
                turns.c.session_id == session_id, turns.c.status == TurnStatus.PENDING.value
            )
        )
        if pending is not None:
            raise StorageConflict(STATE_CONFLICT)
        sequence = session.revision + 1
        result = await self._session.execute(
            sa.insert(turns)
            .values(
                session_id=session_id,
                client_turn_id=key,
                request_hash=request_hash,
                sequence=sequence,
                corpus_id=scope.corpus_id if scope else None,
                generation_id=scope.generation_id if scope else None,
            )
            .returning(turns)
        )
        turn = mapped(Turn, result.mappings().one())
        await self._session.execute(
            sa.insert(idempotency_records).values(
                session_id=session_id,
                client_id=client_id,
                key=key,
                request_hash=request_hash,
                turn_id=turn.id,
            )
        )
        await self._session.execute(
            sa.update(sessions)
            .where(sessions.c.id == session_id)
            .values(
                revision=sequence,
                last_activity_at=sa.func.now(),
                idle_expires_at=sa.func.least(
                    sessions.c.absolute_expires_at, sa.func.now() + sa.text("interval '24 hours'")
                ),
            )
        )
        return turn

    async def finish(
        self,
        session_id: UUID,
        client_id: str,
        turn_id: UUID,
        response: JsonValue,
        *,
        failed: bool = False,
    ) -> Turn:
        """Finish a reserved turn exactly once in the same transaction as its messages."""
        await SessionRepository(self._session).lock(session_id, client_id)
        result = await self._session.execute(
            sa.update(turns)
            .where(
                turns.c.session_id == session_id,
                turns.c.id == turn_id,
                turns.c.status == TurnStatus.PENDING.value,
            )
            .values(
                status=TurnStatus.FAILED.value if failed else TurnStatus.COMPLETED.value,
                response=response,
                completed_at=sa.func.now(),
            )
            .returning(turns)
        )
        row = result.mappings().one_or_none()
        if row is None:
            raise StorageConflict(STATE_CONFLICT)
        return mapped(Turn, row)

    async def get(self, session_id: UUID, client_id: str, key: str) -> IdempotencyRecord:
        """Read an existing reservation only through a live owned session."""
        await SessionRepository(self._session).lock(session_id, client_id)
        result = await self._session.execute(
            sa.select(idempotency_records).where(
                idempotency_records.c.session_id == session_id,
                idempotency_records.c.client_id == client_id,
                idempotency_records.c.key == key,
            )
        )
        return mapped(IdempotencyRecord, result.mappings().one_or_none())
