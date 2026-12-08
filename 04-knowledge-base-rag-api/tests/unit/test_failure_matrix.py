"""Test the failure and degradation matrix with fakes."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import OperationalError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.concurrency import AskConcurrencyGate
from app.api.errors import ApiError, error_body, register_exception_handlers
from app.domain.enums import AnswerStatus
from app.domain.errors import SchemaRevisionError
from app.indexing.errors import (
    IndexGenerationMismatch,
    IndexUnavailable,
    IndexValidationError,
)
from app.services.answer_schemas import CoverageSummary, PublishedAnswer
from app.texts.api import (
    ERROR_CONCURRENCY,
    ERROR_DATABASE_UNAVAILABLE,
    ERROR_DEADLINE,
    ERROR_INDEX_UNAVAILABLE,
    ERROR_PROVIDER,
    ERROR_SPEND_CAP,
)


def test_error_envelope_shape() -> None:
    """Public errors always expose request_id + code/message/retryable."""
    body = error_body(
        request_id="r1",
        code="CONCURRENCY_LIMIT",
        message=ERROR_CONCURRENCY,
        retryable=True,
    )
    assert body["request_id"] == "r1"
    assert body["error"]["code"] == "CONCURRENCY_LIMIT"
    assert body["error"]["retryable"] is True


@pytest.mark.asyncio
async def test_http_deadline_and_concurrency_mapping() -> None:
    """504 and 429 map to REQUEST_DEADLINE and CONCURRENCY_LIMIT."""
    application = FastAPI()
    register_exception_handlers(application)

    @application.get("/deadline")
    async def _deadline() -> None:
        """Raise a gateway timeout for deadline mapping coverage."""
        raise StarletteHTTPException(status_code=504, detail="late")

    @application.get("/busy")
    async def _busy() -> None:
        """Raise a rate-limit status for concurrency mapping coverage."""
        raise StarletteHTTPException(status_code=429, detail="busy")

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        late = await client.get("/deadline")
        busy = await client.get("/busy")
    assert late.status_code == 504
    assert late.json()["error"]["code"] == "REQUEST_DEADLINE"
    assert late.json()["error"]["message"] == ERROR_DEADLINE
    assert busy.status_code == 429
    assert busy.json()["error"]["code"] == "CONCURRENCY_LIMIT"


@pytest.mark.asyncio
async def test_provider_and_index_unavailability_mapping() -> None:
    """OpenAI-style validation becomes 502; index mismatch becomes 503."""
    application = FastAPI()
    register_exception_handlers(application)

    @application.get("/provider")
    async def _provider() -> None:
        """Raise a provider validation error for 502 mapping coverage."""
        raise IndexValidationError("analysis_provider_failed")

    @application.get("/index")
    async def _index() -> None:
        """Raise an index mismatch for 503 mapping coverage."""
        raise IndexGenerationMismatch("alias drift")

    @application.get("/transport")
    async def _transport() -> None:
        """Raise a typed index transport outage for 503 mapping coverage."""
        raise IndexUnavailable("connection refused")

    @application.get("/schema")
    async def _schema() -> None:
        """Raise a schema revision error for readiness mapping coverage."""
        raise SchemaRevisionError("bad revision")

    @application.get("/db")
    async def _db() -> None:
        """Raise an operational DB error for unavailable mapping coverage."""
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        provider = await client.get("/provider")
        index = await client.get("/index")
        unavailable = await client.get("/transport")
        schema = await client.get("/schema")
        db = await client.get("/db")
    assert provider.status_code == 502
    assert provider.json()["error"]["code"] == "PROVIDER_ERROR"
    assert provider.json()["error"]["message"] == ERROR_PROVIDER
    assert index.status_code == 503
    assert index.json()["error"]["code"] == "INDEX_UNAVAILABLE"
    assert unavailable.status_code == 503
    assert unavailable.json()["error"]["code"] == "INDEX_UNAVAILABLE"
    assert unavailable.json()["error"]["message"] == ERROR_INDEX_UNAVAILABLE
    assert unavailable.json()["error"]["retryable"] is True
    assert schema.status_code == 503
    assert db.status_code == 503
    assert db.json()["error"]["code"] == "DATABASE_UNAVAILABLE"
    assert db.json()["error"]["message"] == ERROR_DATABASE_UNAVAILABLE
    assert db.json()["error"]["retryable"] is True


@pytest.mark.asyncio
async def test_index_validation_ignores_provider_substring_without_typed_code() -> None:
    """Messages mentioning provider without typed code must not become 502."""
    application = FastAPI()
    register_exception_handlers(application)

    @application.get("/noise")
    async def _noise() -> None:
        """Raise a domain validation whose message contains 'provider' accidentally."""
        raise IndexValidationError("selected evidence provider label mismatch")

    @application.get("/typed-expired")
    async def _expired() -> None:
        """Raise SOURCE_GENERATION_EXPIRED via typed code."""
        raise IndexValidationError("SOURCE_GENERATION_EXPIRED", code="SOURCE_GENERATION_EXPIRED")

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        noise = await client.get("/noise")
        expired = await client.get("/typed-expired")
    assert noise.status_code == 503
    assert noise.json()["error"]["code"] == "INDEX_UNAVAILABLE"
    assert expired.status_code == 410
    assert expired.json()["error"]["code"] == "SOURCE_GENERATION_EXPIRED"


@pytest.mark.asyncio
async def test_spend_cap_api_error() -> None:
    """Spend cap surfaces as non-retryable 429 SPEND_CAP."""
    application = FastAPI()
    register_exception_handlers(application)

    @application.get("/cap")
    async def _cap() -> None:
        """Raise a spend-cap API error for non-retryable 429 coverage."""
        raise ApiError("SPEND_CAP", ERROR_SPEND_CAP, status_code=429, retryable=False)

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/cap")
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "SPEND_CAP"
    assert response.json()["error"]["retryable"] is False


@pytest.mark.asyncio
async def test_concurrency_gate_rejects_overflow() -> None:
    """Full queue raises retryable CONCURRENCY_LIMIT."""
    gate = AskConcurrencyGate(max_active=1, queue_size=0, queue_timeout_seconds=0.1)
    async with gate.acquire():
        with pytest.raises(ApiError) as exc:
            async with gate.acquire():
                pass
    assert exc.value.status_code == 429
    assert exc.value.code == "CONCURRENCY_LIMIT"


def test_provider_failure_answer_is_error_not_abstained() -> None:
    """Technical provider failures must publish error, never abstained."""
    answer = PublishedAnswer(
        status=AnswerStatus.ERROR,
        grounded=False,
        claims=(),
        coverage=CoverageSummary(answered_parts=0, total_parts=0),
        trace_notes=("analysis_provider_error",),
    )
    assert answer.status is AnswerStatus.ERROR
    assert answer.status.value != AnswerStatus.ABSTAINED.value
