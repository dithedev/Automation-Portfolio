"""Expose readiness without spending AI tokens."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import DatabaseDep, IndexDep, SettingsDep
from app.api.schemas import ReadyResponse
from app.repositories.unit_of_work import UnitOfWork
from app.texts.api import ERROR_NOT_READY, READY_ROUTE_DESCRIPTION, READY_ROUTE_SUMMARY

router = APIRouter(tags=["health"])


@router.get(
    "/ready",
    response_model=ReadyResponse,
    summary=READY_ROUTE_SUMMARY,
    description=READY_ROUTE_DESCRIPTION,
)
async def ready(
    settings: SettingsDep,
    database: DatabaseDep,
    index: IndexDep,
) -> ReadyResponse:
    """Check schema revision, active generation, and Qdrant alias agreement."""
    db_ok = False
    active_ok = False
    alias_ok = False
    detail: str | None = None
    try:
        await database.check_revision()
        db_ok = True
        async with UnitOfWork(database.sessions) as work:
            corpus = await work.corpora.get_by_name(settings.default_corpus_name)
            if corpus is None or corpus.active_generation_id is None:
                detail = ERROR_NOT_READY
            else:
                active = await work.generations.get_active(corpus.id)
                if active is None:
                    detail = ERROR_NOT_READY
                else:
                    active_ok = True
                    alias_target = await index.get_alias_target(settings.qdrant_active_alias)
                    alias_ok = alias_target == active.collection_name
                    if not alias_ok:
                        detail = ERROR_NOT_READY
    except Exception:  # noqa: BLE001
        detail = ERROR_NOT_READY

    status = "ready" if db_ok and active_ok and alias_ok else "not_ready"
    return ReadyResponse(
        status=status,
        database=db_ok,
        active_generation=active_ok,
        qdrant_alias=alias_ok,
        detail=detail,
    )
