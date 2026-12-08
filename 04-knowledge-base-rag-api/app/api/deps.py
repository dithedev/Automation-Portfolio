"""Resolve request-scoped adapters from application state."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, Request

from app.api.concurrency import AskConcurrencyGate
from app.api.errors import ApiError
from app.config import Settings
from app.indexing.embeddings import DenseEmbeddingService
from app.repositories.database import Database
from app.repositories.qdrant import QdrantIndexRepository
from app.texts.api import (
    ERROR_CLIENT_ID_REQUIRED,
    ERROR_INVALID_UUID,
    ERROR_SESSION_UNAUTHORIZED,
)


def get_settings(request: Request) -> Settings:
    """Return settings retained on the application state."""
    return request.app.state.settings  # type: ignore[no-any-return]


def get_database(request: Request) -> Database:
    """Return the shared database pool."""
    return request.app.state.database  # type: ignore[no-any-return]


def get_index(request: Request) -> QdrantIndexRepository:
    """Return the Qdrant index repository."""
    return request.app.state.index  # type: ignore[no-any-return]


def get_embeddings(request: Request) -> DenseEmbeddingService:
    """Return the dense embedding service."""
    return request.app.state.embeddings  # type: ignore[no-any-return]


def get_ask_gate(request: Request) -> AskConcurrencyGate:
    """Return the process-local ask concurrency gate."""
    return request.app.state.ask_gate  # type: ignore[no-any-return]


def require_session_token(
    x_session_token: Annotated[str | None, Header()] = None,
) -> str:
    """Require a non-empty opaque session token header."""
    if not x_session_token or not x_session_token.strip():
        raise ApiError(
            "SESSION_UNAUTHORIZED",
            ERROR_SESSION_UNAUTHORIZED,
            status_code=401,
            retryable=False,
        )
    return x_session_token.strip()


def optional_client_id(
    request: Request,
    x_client_id: Annotated[str | None, Header()] = None,
) -> str:
    """Use an explicit client id, or a local demo default when not public_mode."""
    if x_client_id and x_client_id.strip():
        return x_client_id.strip()[:128]
    settings = get_settings(request)
    if settings.public_mode:
        raise ApiError(
            "VALIDATION_ERROR",
            ERROR_CLIENT_ID_REQUIRED,
            status_code=400,
            retryable=False,
        )
    return "local-demo-client"


SettingsDep = Annotated[Settings, Depends(get_settings)]
DatabaseDep = Annotated[Database, Depends(get_database)]
IndexDep = Annotated[QdrantIndexRepository, Depends(get_index)]
EmbeddingsDep = Annotated[DenseEmbeddingService, Depends(get_embeddings)]
AskGateDep = Annotated[AskConcurrencyGate, Depends(get_ask_gate)]
SessionTokenDep = Annotated[str, Depends(require_session_token)]
ClientIdDep = Annotated[str, Depends(optional_client_id)]


def parse_uuid(value: str, *, code: str = "VALIDATION_ERROR") -> UUID:
    """Parse a path/query UUID or raise an API validation error."""
    try:
        return UUID(value)
    except ValueError as exc:
        raise ApiError(code, ERROR_INVALID_UUID, status_code=422, retryable=False) from exc
