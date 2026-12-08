"""Create the HTTP application with health, ready, ask, sources, and sessions."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict
from starlette.middleware.base import BaseHTTPMiddleware

from app import asyncio_compat as _asyncio_compat  # noqa: F401 - Windows Selector policy
from app.api.concurrency import AskConcurrencyGate
from app.api.errors import register_exception_handlers, request_id_from
from app.api.routes import ask as ask_routes
from app.api.routes import ready as ready_routes
from app.api.routes import sessions as sessions_routes
from app.api.routes import sources as sources_routes
from app.config import Settings, get_settings
from app.cost.spend import SpendTracker
from app.indexing.embeddings import DenseEmbeddingService
from app.ingestion.tokenization import TiktokenTokenizer
from app.observability.logging import configure_structured_logging
from app.providers.embeddings import EmbeddingProvider
from app.providers.openai_embeddings import OpenAIEmbeddingProvider
from app.repositories.database import Database
from app.repositories.embedding_cache import PostgresEmbeddingCache
from app.repositories.qdrant import QdrantIndexRepository, create_qdrant_client
from app.texts.api import (
    API_DESCRIPTION,
    API_TITLE,
    HEALTH_ROUTE_DESCRIPTION,
    HEALTH_ROUTE_SUMMARY,
    UI_INDEX_DESCRIPTION,
    UI_INDEX_SUMMARY,
)

_WEB_DIR = Path(__file__).resolve().parent / "web"


class HealthResponse(BaseModel):
    """Represent process liveness without asserting external-service readiness."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"


def health() -> HealthResponse:
    """Return liveness without accessing storage, model providers, or the network."""
    return HealthResponse()


class RequestIdMiddleware(BaseHTTPMiddleware):
    """Stamp every request with a stable request id for the error contract."""

    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        """Attach request_id early and echo it on the response."""
        rid = request_id_from(request)
        response = await call_next(request)
        response.headers["X-Request-Id"] = rid
        return response


def _embedding_service(settings: Settings, database: Database) -> DenseEmbeddingService:
    """Build OpenAI embeddings (API key is required in Settings)."""
    provider: EmbeddingProvider = OpenAIEmbeddingProvider(
        api_key=settings.openai_api_key.get_secret_value(),
        timeout_seconds=settings.openai_timeout_seconds,
        max_retries=settings.embedding_max_retries,
    )
    return DenseEmbeddingService(
        provider,
        TiktokenTokenizer(),
        model=settings.embedding_model,
        dimensions=settings.embedding_dimensions,
        batch_size=settings.embedding_batch_size,
        max_input_tokens=settings.embedding_max_input_tokens,
        max_batch_tokens=settings.embedding_max_batch_tokens,
        cache=PostgresEmbeddingCache(database.sessions),
    )


def create_app(*, check_database: bool = True) -> FastAPI:
    """Build an application instance and optionally wire storage dependencies."""

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        """Open shared adapters once and dispose them on shutdown."""
        settings = get_settings()
        configure_structured_logging()
        application.state.settings = settings
        application.state.ask_gate = AskConcurrencyGate(
            max_active=settings.ask_max_active,
            queue_size=settings.ask_queue_size,
            queue_timeout_seconds=settings.ask_queue_timeout_seconds,
        )
        application.state.spend_tracker = SpendTracker.from_settings(
            demo_cap_usd=settings.demo_spend_cap_usd,
            monthly_cap_usd=settings.monthly_spend_cap_usd,
            default_model_id=settings.active_openai_model,
        )
        if not check_database:
            yield
            return

        database = Database(settings)
        api_key = (
            settings.qdrant_api_key.get_secret_value()
            if settings.qdrant_api_key is not None
            else None
        )
        qdrant = create_qdrant_client(
            str(settings.qdrant_url),
            settings.qdrant_timeout_seconds,
            api_key=api_key,
        )
        index = QdrantIndexRepository(
            qdrant,
            upsert_batch_size=settings.qdrant_upsert_batch_size,
        )
        embeddings = _embedding_service(settings, database)
        try:
            await database.check_revision()
            application.state.database = database
            application.state.qdrant = qdrant
            application.state.index = index
            application.state.embeddings = embeddings
            yield
        finally:
            await embeddings.close()
            close = getattr(qdrant, "close", None)
            if close is not None:
                await close()
            await database.close()

    application = FastAPI(
        lifespan=lifespan,
        title=API_TITLE,
        description=API_DESCRIPTION,
    )
    settings = get_settings()
    origins = settings.cors_origin_list
    if origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
            allow_headers=["*"],
        )
    application.add_middleware(RequestIdMiddleware)
    register_exception_handlers(application)

    application.add_api_route(
        path="/health",
        endpoint=health,
        methods=["GET"],
        response_model=HealthResponse,
        summary=HEALTH_ROUTE_SUMMARY,
        description=HEALTH_ROUTE_DESCRIPTION,
    )
    application.include_router(ready_routes.router)
    application.include_router(ask_routes.router)
    application.include_router(sources_routes.router)
    application.include_router(sessions_routes.router)

    if _WEB_DIR.is_dir():
        application.mount("/static", StaticFiles(directory=_WEB_DIR), name="static")

        @application.get(
            "/",
            summary=UI_INDEX_SUMMARY,
            description=UI_INDEX_DESCRIPTION,
        )
        async def ui_index() -> FileResponse:
            """Serve the standalone ask UI."""
            return FileResponse(_WEB_DIR / "index.html")

    return application


app = create_app()
