"""Map domain and transport failures to the stable API error contract."""

from __future__ import annotations

import traceback
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError, OperationalError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.constants import EVENT_UNEXPECTED_ERROR
from app.domain.errors import SchemaRevisionError, ScopeNotFound, StorageConflict
from app.indexing.errors import (
    IndexGenerationMismatch,
    IndexUnavailable,
    IndexValidationError,
)
from app.observability.logging import emit_event, sanitize_exception_text
from app.texts.api import (
    ERROR_BODY_TOO_LARGE,
    ERROR_CONCURRENCY,
    ERROR_DATABASE_UNAVAILABLE,
    ERROR_DEADLINE,
    ERROR_INDEX_UNAVAILABLE,
    ERROR_INTERNAL,
    ERROR_PROVIDER,
    ERROR_REVISION_CONFLICT,
    ERROR_SESSION_FORBIDDEN,
    ERROR_SOURCE_EXPIRED,
    ERROR_VALIDATION,
)


class ApiError(Exception):
    """Carry a stable public error code and HTTP status for handlers."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int,
        retryable: bool = False,
        request_id: str | None = None,
        session: dict[str, Any] | None = None,
    ) -> None:
        """Retain the public error payload without leaking internals."""
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.retryable = retryable
        self.request_id = request_id
        self.session = session


def error_body(
    *,
    request_id: str,
    code: str,
    message: str,
    retryable: bool,
    session: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the unified error JSON object."""
    body: dict[str, Any] = {
        "request_id": request_id,
        "error": {
            "code": code,
            "message": message,
            "retryable": retryable,
        },
    }
    if session is not None:
        body["session"] = session
    return body


def request_id_from(request: Request) -> str:
    """Prefer an incoming request id header, otherwise mint one."""
    existing = request.headers.get("x-request-id") or getattr(request.state, "request_id", None)
    if isinstance(existing, str) and existing.strip():
        return existing.strip()
    minted = str(uuid4())
    request.state.request_id = minted
    return minted


async def handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
    """Serialize ApiError into the public envelope."""
    rid = exc.request_id or request_id_from(request)
    return JSONResponse(
        status_code=exc.status_code,
        content=error_body(
            request_id=rid,
            code=exc.code,
            message=exc.message,
            retryable=exc.retryable,
            session=exc.session,
        ),
    )


async def handle_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
    """Map request body validation failures to HTTP 422."""
    del exc
    return JSONResponse(
        status_code=422,
        content=error_body(
            request_id=request_id_from(request),
            code="VALIDATION_ERROR",
            message=ERROR_VALIDATION,
            retryable=False,
        ),
    )


async def handle_http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """Map Starlette HTTP errors into the unified envelope."""
    code = "HTTP_ERROR"
    message = str(exc.detail) if exc.detail else ERROR_INTERNAL
    retryable = exc.status_code in {429, 503, 504}
    if exc.status_code == 429:
        code = "CONCURRENCY_LIMIT"
        message = ERROR_CONCURRENCY
    elif exc.status_code == 413:
        code = "BODY_TOO_LARGE"
        message = ERROR_BODY_TOO_LARGE
    elif exc.status_code == 504:
        code = "REQUEST_DEADLINE"
        message = ERROR_DEADLINE
    return JSONResponse(
        status_code=exc.status_code,
        content=error_body(
            request_id=request_id_from(request),
            code=code,
            message=message,
            retryable=retryable,
        ),
    )


async def handle_conflict(request: Request, exc: StorageConflict) -> JSONResponse:
    """Map session revision and idempotency conflicts to HTTP 409."""
    del exc
    return JSONResponse(
        status_code=409,
        content=error_body(
            request_id=request_id_from(request),
            code="REVISION_CONFLICT",
            message=ERROR_REVISION_CONFLICT,
            retryable=True,
        ),
    )


async def handle_scope(request: Request, exc: ScopeNotFound) -> JSONResponse:
    """Hide missing foreign resources behind a session forbid response."""
    del exc
    return JSONResponse(
        status_code=403,
        content=error_body(
            request_id=request_id_from(request),
            code="SESSION_FORBIDDEN",
            message=ERROR_SESSION_FORBIDDEN,
            retryable=False,
        ),
    )


async def handle_schema(request: Request, exc: SchemaRevisionError) -> JSONResponse:
    """Treat incompatible schema revisions as retryable unavailability."""
    del exc
    return JSONResponse(
        status_code=503,
        content=error_body(
            request_id=request_id_from(request),
            code="INDEX_UNAVAILABLE",
            message=ERROR_INDEX_UNAVAILABLE,
            retryable=True,
        ),
    )


async def handle_generation(request: Request, exc: IndexGenerationMismatch) -> JSONResponse:
    """Treat alias/generation disagreement as index unavailability."""
    del exc
    return JSONResponse(
        status_code=503,
        content=error_body(
            request_id=request_id_from(request),
            code="INDEX_UNAVAILABLE",
            message=ERROR_INDEX_UNAVAILABLE,
            retryable=True,
        ),
    )


async def handle_index_unavailable(request: Request, exc: IndexUnavailable) -> JSONResponse:
    """Map vector-index transport outages to retryable HTTP 503."""
    del exc
    return JSONResponse(
        status_code=503,
        content=error_body(
            request_id=request_id_from(request),
            code="INDEX_UNAVAILABLE",
            message=ERROR_INDEX_UNAVAILABLE,
            retryable=True,
        ),
    )


async def handle_index_validation(
    request: Request,
    exc: IndexValidationError,
) -> JSONResponse:
    """Map index validation failures to 410/502/503 via typed ``exc.code`` only."""
    if getattr(exc, "code", None) == "SOURCE_GENERATION_EXPIRED":
        return JSONResponse(
            status_code=410,
            content=error_body(
                request_id=request_id_from(request),
                code="SOURCE_GENERATION_EXPIRED",
                message=ERROR_SOURCE_EXPIRED,
                retryable=False,
            ),
        )
    if getattr(exc, "code", None) == "PROVIDER_ERROR":
        return JSONResponse(
            status_code=502,
            content=error_body(
                request_id=request_id_from(request),
                code="PROVIDER_ERROR",
                message=ERROR_PROVIDER,
                retryable=True,
            ),
        )
    return JSONResponse(
        status_code=503,
        content=error_body(
            request_id=request_id_from(request),
            code="INDEX_UNAVAILABLE",
            message=ERROR_INDEX_UNAVAILABLE,
            retryable=True,
        ),
    )


async def handle_database(request: Request, exc: Exception) -> JSONResponse:
    """Map PostgreSQL connectivity failures to retryable 503."""
    del exc
    return JSONResponse(
        status_code=503,
        content=error_body(
            request_id=request_id_from(request),
            code="DATABASE_UNAVAILABLE",
            message=ERROR_DATABASE_UNAVAILABLE,
            retryable=True,
        ),
    )


async def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
    """Sanitize unexpected failures without leaking internals."""
    rid = request_id_from(request)
    emit_event(
        EVENT_UNEXPECTED_ERROR,
        request_id=rid,
        level=40,
        exception_class=type(exc).__name__,
        cause=sanitize_exception_text(str(exc)),
        traceback=sanitize_exception_text(traceback.format_exc()),
    )
    return JSONResponse(
        status_code=500,
        content=error_body(
            request_id=rid,
            code="INTERNAL_ERROR",
            message=ERROR_INTERNAL,
            retryable=False,
        ),
    )


def register_exception_handlers(application: FastAPI) -> None:
    """Attach handlers that always return the unified error envelope."""
    # Starlette types handlers against Exception; our handlers are narrower.
    application.add_exception_handler(ApiError, handle_api_error)  # type: ignore[arg-type]
    application.add_exception_handler(RequestValidationError, handle_validation)  # type: ignore[arg-type]
    application.add_exception_handler(StarletteHTTPException, handle_http)  # type: ignore[arg-type]
    application.add_exception_handler(StorageConflict, handle_conflict)  # type: ignore[arg-type]
    application.add_exception_handler(ScopeNotFound, handle_scope)  # type: ignore[arg-type]
    application.add_exception_handler(SchemaRevisionError, handle_schema)  # type: ignore[arg-type]
    application.add_exception_handler(IndexGenerationMismatch, handle_generation)  # type: ignore[arg-type]
    application.add_exception_handler(IndexUnavailable, handle_index_unavailable)  # type: ignore[arg-type]
    application.add_exception_handler(IndexValidationError, handle_index_validation)  # type: ignore[arg-type]
    application.add_exception_handler(OperationalError, handle_database)
    application.add_exception_handler(DBAPIError, handle_database)
    application.add_exception_handler(Exception, handle_unexpected)
