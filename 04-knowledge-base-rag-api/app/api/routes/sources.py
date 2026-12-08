"""Serve retained canonical sources for citation drawers."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from app.api.deps import DatabaseDep, SettingsDep
from app.api.errors import ApiError
from app.api.sanitize import sanitize_markdown
from app.api.schemas import SourceDocumentResponse, SourceListItem, SourceListResponse
from app.domain.models import GenerationScope
from app.repositories.unit_of_work import UnitOfWork
from app.texts.api import (
    ERROR_INVALID_DOCUMENT_ID,
    ERROR_SOURCE_EXPIRED,
    ERROR_SOURCE_NOT_FOUND,
    SOURCES_GET_DESCRIPTION,
    SOURCES_GET_SUMMARY,
    SOURCES_LIST_DESCRIPTION,
    SOURCES_LIST_SUMMARY,
)

router = APIRouter(prefix="/v1/sources", tags=["sources"])


async def _active_scope(database: DatabaseDep, settings: SettingsDep) -> GenerationScope:
    """Resolve the published corpus generation or raise unavailable."""
    async with UnitOfWork(database.sessions) as work:
        corpus = await work.corpora.get_by_name(settings.default_corpus_name)
        if corpus is None or corpus.active_generation_id is None:
            raise ApiError(
                "INDEX_UNAVAILABLE",
                ERROR_SOURCE_NOT_FOUND,
                status_code=503,
                retryable=True,
            )
        active = await work.generations.get_active(corpus.id)
        if active is None:
            raise ApiError(
                "INDEX_UNAVAILABLE",
                ERROR_SOURCE_NOT_FOUND,
                status_code=503,
                retryable=True,
            )
        return GenerationScope(corpus_id=corpus.id, generation_id=active.id)


@router.get(
    "",
    response_model=SourceListResponse,
    summary=SOURCES_LIST_SUMMARY,
    description=SOURCES_LIST_DESCRIPTION,
)
async def list_sources(
    settings: SettingsDep,
    database: DatabaseDep,
    *,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    after_id: Annotated[UUID | None, Query()] = None,
) -> SourceListResponse:
    """List active generation documents with keyset pagination."""
    scope = await _active_scope(database, settings)
    async with UnitOfWork(database.sessions) as work:
        page = await work.documents.list_page(scope, after_id=after_id, limit=limit)
    items = [
        SourceListItem(
            document_id=doc.document_id,
            title=doc.title,
            version=doc.version,
            authority=doc.authority,
            status=doc.status,
        )
        for doc in page
    ]
    next_cursor = str(page[-1].id) if len(page) == limit else None
    return SourceListResponse(
        items=items,
        next_cursor=next_cursor,
        generation_id=scope.generation_id,
    )


@router.get(
    "/{document_id}",
    response_model=SourceDocumentResponse,
    summary=SOURCES_GET_SUMMARY,
    description=SOURCES_GET_DESCRIPTION,
)
async def get_source(
    document_id: str,
    settings: SettingsDep,
    database: DatabaseDep,
    *,
    generation: Annotated[UUID | None, Query()] = None,
) -> SourceDocumentResponse:
    """Return sanitized canonical text for one retained document version."""
    if "/" in document_id or "\\" in document_id or ".." in document_id:
        raise ApiError(
            "VALIDATION_ERROR",
            ERROR_INVALID_DOCUMENT_ID,
            status_code=422,
            retryable=False,
        )

    async with UnitOfWork(database.sessions) as work:
        corpus = await work.corpora.get_by_name(settings.default_corpus_name)
        if corpus is None:
            raise ApiError(
                "INDEX_UNAVAILABLE",
                ERROR_SOURCE_NOT_FOUND,
                status_code=503,
                retryable=True,
            )
        if generation is not None:
            scope = GenerationScope(corpus_id=corpus.id, generation_id=generation)
            gen = await work.generations.get(scope)
            if gen is None:
                raise ApiError(
                    "SOURCE_GENERATION_EXPIRED",
                    ERROR_SOURCE_EXPIRED,
                    status_code=410,
                    retryable=False,
                )
        else:
            active = await work.generations.get_active(corpus.id)
            if active is None:
                raise ApiError(
                    "INDEX_UNAVAILABLE",
                    ERROR_SOURCE_NOT_FOUND,
                    status_code=503,
                    retryable=True,
                )
            scope = GenerationScope(corpus_id=corpus.id, generation_id=active.id)

        document = await work.documents.get_by_document_id(scope, document_id)
        if document is None:
            # Distinguish pruned generation vs missing id when generation was explicit.
            if generation is not None:
                raise ApiError(
                    "SOURCE_GENERATION_EXPIRED",
                    ERROR_SOURCE_EXPIRED,
                    status_code=410,
                    retryable=False,
                )
            raise ApiError(
                "SOURCE_NOT_FOUND",
                ERROR_SOURCE_NOT_FOUND,
                status_code=404,
                retryable=False,
            )

    return SourceDocumentResponse(
        document_id=document.document_id,
        title=document.title,
        version=document.version,
        generation_id=scope.generation_id,
        content_type="text/markdown",
        content=sanitize_markdown(document.canonical_text),
    )
