"""Create, inspect, and delete conversation sessions."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter

from app.api.deps import (
    ClientIdDep,
    DatabaseDep,
    EmbeddingsDep,
    IndexDep,
    SessionTokenDep,
    SettingsDep,
)
from app.api.errors import ApiError
from app.api.schemas import (
    CreateSessionResponse,
    DeleteSessionResponse,
    SessionMessage,
    SessionMessagesResponse,
)
from app.domain.errors import ScopeNotFound
from app.services.conversations import ConversationService
from app.texts.api import (
    ERROR_SESSION_FORBIDDEN,
    SESSIONS_CREATE_DESCRIPTION,
    SESSIONS_CREATE_SUMMARY,
    SESSIONS_DELETE_DESCRIPTION,
    SESSIONS_DELETE_SUMMARY,
    SESSIONS_MESSAGES_DESCRIPTION,
    SESSIONS_MESSAGES_SUMMARY,
)

router = APIRouter(prefix="/v1/sessions", tags=["sessions"])


def _service(
    settings: SettingsDep,
    database: DatabaseDep,
    index: IndexDep,
    embeddings: EmbeddingsDep,
) -> ConversationService:
    """Build a conversation service for the current request."""
    return ConversationService(
        settings=settings,
        database=database,
        index=index,
        embeddings=embeddings,
    )


@router.post(
    "",
    response_model=CreateSessionResponse,
    summary=SESSIONS_CREATE_SUMMARY,
    description=SESSIONS_CREATE_DESCRIPTION,
)
async def create_session(
    settings: SettingsDep,
    database: DatabaseDep,
    index: IndexDep,
    embeddings: EmbeddingsDep,
    client_id: ClientIdDep,
) -> CreateSessionResponse:
    """Create an opaque session token for conversational asks."""
    service = _service(settings, database, index, embeddings)
    session, token = await service.create_session(client_id)
    return CreateSessionResponse(
        session_id=session.id,
        token=token,
        revision=session.revision,
        idle_expires_at=session.idle_expires_at.isoformat(),
        absolute_expires_at=session.absolute_expires_at.isoformat(),
    )


@router.get(
    "/{session_id}/messages",
    response_model=SessionMessagesResponse,
    summary=SESSIONS_MESSAGES_SUMMARY,
    description=SESSIONS_MESSAGES_DESCRIPTION,
)
async def list_messages(
    session_id: UUID,
    settings: SettingsDep,
    database: DatabaseDep,
    index: IndexDep,
    embeddings: EmbeddingsDep,
    client_id: ClientIdDep,
    token: SessionTokenDep,
) -> SessionMessagesResponse:
    """List recent completed messages for an owned session."""
    service = _service(settings, database, index, embeddings)
    try:
        session, messages = await service.list_messages(client_id, session_id, token)
    except ScopeNotFound as exc:
        raise ApiError(
            "SESSION_FORBIDDEN",
            ERROR_SESSION_FORBIDDEN,
            status_code=403,
        ) from exc
    return SessionMessagesResponse(
        session_id=session.id,
        revision=session.revision,
        messages=[
            SessionMessage(
                message_id=message.id,
                turn_id=message.turn_id,
                role=message.role.value if hasattr(message.role, "value") else str(message.role),
                content=message.content,
                created_at=message.created_at.isoformat(),
            )
            for message in messages
        ],
    )


@router.delete(
    "/{session_id}",
    response_model=DeleteSessionResponse,
    summary=SESSIONS_DELETE_SUMMARY,
    description=SESSIONS_DELETE_DESCRIPTION,
)
async def delete_session(
    session_id: UUID,
    settings: SettingsDep,
    database: DatabaseDep,
    index: IndexDep,
    embeddings: EmbeddingsDep,
    client_id: ClientIdDep,
    token: SessionTokenDep,
) -> DeleteSessionResponse:
    """Delete one owned session and cascade transcript state."""
    service = _service(settings, database, index, embeddings)
    try:
        deleted = await service.delete_session(client_id, session_id, token)
    except ScopeNotFound as exc:
        raise ApiError(
            "SESSION_FORBIDDEN",
            ERROR_SESSION_FORBIDDEN,
            status_code=403,
        ) from exc
    return DeleteSessionResponse(deleted=deleted)
