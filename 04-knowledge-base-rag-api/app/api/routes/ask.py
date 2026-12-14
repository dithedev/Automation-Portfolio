"""Stateless and session-scoped ask endpoints."""

from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter, Request

from app.api.deps import (
    AskGateDep,
    ClientIdDep,
    DatabaseDep,
    EmbeddingsDep,
    IndexDep,
    SettingsDep,
)
from app.api.errors import ApiError, request_id_from
from app.api.mapping import map_ask_result
from app.api.schemas import AskRequest, AskResponse
from app.constants import (
    EVENT_ASK_FINISHED,
    EVENT_ASK_REJECTED,
    EVENT_ASK_STARTED,
    EVENT_DEADLINE,
    EVENT_SPEND_CAP,
)
from app.cost.spend import SpendCapExceededError, SpendTracker
from app.domain.errors import ScopeNotFound, StorageConflict
from app.evaluation.usage import TokenUsage, UsageAccumulator
from app.observability.ask_request_context import (
    begin_ask_side_channel,
    clear_ask_side_channel,
    get_ask_side_channel,
    persist_latency_snapshot,
)
from app.observability.latency import LatencyRecorder
from app.observability.logging import emit_event
from app.providers.deadline import set_deadline_clock
from app.providers.llm import ParseCallMetadata
from app.providers.retry import DeadlineClock, DeadlineExceededError
from app.services.ask_pipeline import ask
from app.services.conversations import ConversationService
from app.texts.api import (
    ASK_ROUTE_DESCRIPTION,
    ASK_ROUTE_SUMMARY,
    ERROR_BODY_TOO_LARGE,
    ERROR_DEADLINE,
    ERROR_DEADLINE_EXHAUSTED,
    ERROR_REVISION_CONFLICT,
    ERROR_SESSION_FIELDS_REQUIRED,
    ERROR_SESSION_FORBIDDEN,
    ERROR_SPEND_CAP,
    ERROR_VALIDATION,
)


def _deadline_api_error(*, request_id: str) -> ApiError:
    """Build REQUEST_DEADLINE; attach session.revision only after confirmed cleanup."""
    side = get_ask_side_channel()
    session_payload: dict[str, object] | None = None
    if side is not None:
        try:
            if side.latency_recorder is not None and side.last_latency_trace is None:
                side.last_latency_trace = side.latency_recorder.freeze()
            if side.last_latency_trace is not None:
                persist_latency_snapshot(
                    request_id=request_id,
                    trace=side.last_latency_trace,
                    reason="request_deadline",
                )
        except Exception:
            pass
        if (
            side.cleanup_confirmed
            and side.session_id is not None
            and side.session_revision is not None
        ):
            session_payload = {
                "id": str(side.session_id),
                "revision": side.session_revision,
            }
    return ApiError(
        "REQUEST_DEADLINE",
        ERROR_DEADLINE,
        status_code=504,
        retryable=True,
        session=session_payload,
    )


router = APIRouter(prefix="/v1", tags=["ask"])


def _usage_from_metadata(metadata: tuple[ParseCallMetadata, ...]) -> TokenUsage:
    """Aggregate provider-reported token usage across logical LLM calls."""
    acc = UsageAccumulator()
    for item in metadata:
        acc.record(item.usage)
    return acc.total()


def _spend_tracker(request: Request) -> SpendTracker | None:
    """Return the optional lifespan spend tracker."""
    tracker = getattr(request.app.state, "spend_tracker", None)
    return tracker if isinstance(tracker, SpendTracker) else None


@router.post(
    "/ask",
    response_model=AskResponse,
    summary=ASK_ROUTE_SUMMARY,
    description=ASK_ROUTE_DESCRIPTION,
)
async def post_ask(
    body: AskRequest,
    request: Request,
    settings: SettingsDep,
    database: DatabaseDep,
    index: IndexDep,
    embeddings: EmbeddingsDep,
    gate: AskGateDep,
    client_id: ClientIdDep,
) -> AskResponse:
    """Answer a knowledge question, optionally inside an authenticated session."""
    request_id = request_id_from(request)
    question = body.question.strip()
    if not question:
        raise ApiError("VALIDATION_ERROR", ERROR_VALIDATION, status_code=422)

    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > settings.ask_body_max_bytes:
                raise ApiError(
                    "BODY_TOO_LARGE",
                    ERROR_BODY_TOO_LARGE,
                    status_code=413,
                )
        except ValueError:
            pass

    session_fields = (body.session_id, body.client_turn_id, body.expected_revision)
    if any(field is not None for field in session_fields) and not all(
        field is not None for field in session_fields
    ):
        raise ApiError(
            "VALIDATION_ERROR",
            ERROR_SESSION_FIELDS_REQUIRED,
            status_code=422,
        )

    tracker = _spend_tracker(request)
    if tracker is not None:
        try:
            tracker.reserve_preflight()
        except SpendCapExceededError as exc:
            emit_event(EVENT_SPEND_CAP, request_id=request_id, level=30)
            raise ApiError(
                "SPEND_CAP",
                ERROR_SPEND_CAP,
                status_code=429,
                retryable=False,
            ) from exc

    clock = DeadlineClock(deadline_seconds=float(settings.request_deadline_seconds))
    clock.start()
    set_deadline_clock(clock)
    started = time.perf_counter()
    begin_ask_side_channel()
    emit_event(
        EVENT_ASK_STARTED,
        request_id=request_id,
        sessioned=body.session_id is not None,
        public_mode=settings.public_mode,
    )

    try:
        async with gate.acquire():
            remaining = clock.remaining()
            if remaining <= 0:
                raise DeadlineExceededError(ERROR_DEADLINE_EXHAUSTED)

            async def _run() -> tuple[AskResponse, str | None, str | None, TokenUsage]:
                """Execute session or standalone ask; return internal failure codes separately."""
                if body.session_id is not None:
                    token = request.headers.get("x-session-token")
                    if not token:
                        raise ApiError(
                            "SESSION_UNAUTHORIZED",
                            ERROR_SESSION_FORBIDDEN,
                            status_code=401,
                        )
                    service = ConversationService(
                        settings=settings,
                        database=database,
                        index=index,
                        embeddings=embeddings,
                    )
                    try:
                        outcome = await service.ask(
                            client_id=client_id,
                            token=token,
                            session_id=body.session_id,
                            client_turn_id=body.client_turn_id or "",
                            expected_revision=body.expected_revision or 0,
                            question=question,
                            answer_language=body.answer_language,
                            request_id=request_id,
                        )
                    except StorageConflict as exc:
                        raise ApiError(
                            "REVISION_CONFLICT",
                            ERROR_REVISION_CONFLICT,
                            status_code=409,
                            retryable=True,
                        ) from exc
                    except ScopeNotFound as exc:
                        raise ApiError(
                            "SESSION_FORBIDDEN",
                            ERROR_SESSION_FORBIDDEN,
                            status_code=403,
                        ) from exc
                    return (
                        outcome.response,
                        outcome.failure_stage,
                        outcome.failure_reason_code,
                        _usage_from_metadata(outcome.llm_call_metadata),
                    )

                recorder = LatencyRecorder()
                try:
                    result = await ask(
                        question,
                        corpus_name=settings.default_corpus_name,
                        settings=settings,
                        database=database,
                        index=index,
                        embeddings=embeddings,
                        answer_language=body.answer_language,
                        latency=recorder,
                        request_id=request_id,
                    )
                    response = map_ask_result(
                        result,
                        request_id=request_id,
                        answer_language_override=body.answer_language,
                    )
                    return (
                        response,
                        result.answer.failure_stage,
                        result.answer.failure_reason_code,
                        _usage_from_metadata(result.llm_call_metadata),
                    )
                finally:
                    try:
                        recorder.freeze()
                    except Exception:
                        pass

            try:
                (
                    response,
                    failure_stage,
                    failure_reason_code,
                    ask_usage,
                ) = await asyncio.wait_for(
                    _run(),
                    timeout=max(0.05, remaining),
                )
            except TimeoutError as exc:
                emit_event(EVENT_DEADLINE, request_id=request_id, level=40)
                raise _deadline_api_error(request_id=request_id) from exc

            if tracker is not None and ask_usage.total_tokens > 0:
                try:
                    tracker.record(
                        ask_usage,
                        model_id=settings.active_openai_model,
                    )
                except SpendCapExceededError:
                    # Cap checked preflight; post-record race is non-fatal for response.
                    emit_event(EVENT_SPEND_CAP, request_id=request_id, level=30)

            duration_ms = (time.perf_counter() - started) * 1000.0
            emit_event(
                EVENT_ASK_FINISHED,
                request_id=request_id,
                status=response.status,
                duration_ms=round(duration_ms, 1),
                failure_stage=failure_stage,
                failure_reason_code=failure_reason_code,
                reason_code=response.reason_code,
            )
            return response
    except DeadlineExceededError as exc:
        emit_event(EVENT_DEADLINE, request_id=request_id, level=40)
        raise _deadline_api_error(request_id=request_id) from exc
    except ApiError as exc:
        emit_event(
            EVENT_ASK_REJECTED,
            request_id=request_id,
            code=exc.code,
            status_code=exc.status_code,
            level=30,
        )
        raise
    finally:
        clear_ask_side_channel()
        set_deadline_clock(None)
