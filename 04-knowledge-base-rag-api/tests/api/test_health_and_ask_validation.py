"""Exercise liveness, validation, and concurrency without a live index."""

from collections.abc import Iterator
from contextlib import asynccontextmanager
from typing import cast
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.concurrency import AskConcurrencyGate
from app.api.errors import ApiError
from app.config import get_settings
from app.domain.enums import AnswerStatus
from app.main import create_app
from app.services.answer_schemas import CoverageSummary, PublishedAnswer
from app.services.ask_pipeline import AskResult
from app.texts.api import ERROR_CONCURRENCY


@pytest.fixture
def client() -> Iterator[TestClient]:
    """Build an app with stubbed state for transport-level checks."""
    application = create_app(check_database=False)
    settings = get_settings()
    application.state.settings = settings
    application.state.ask_gate = AskConcurrencyGate(
        max_active=4,
        queue_size=8,
        queue_timeout_seconds=5,
    )
    application.state.database = MagicMock()
    application.state.index = MagicMock()
    application.state.embeddings = MagicMock()
    with TestClient(application) as test_client:
        yield test_client


def test_health(client: TestClient) -> None:
    """Liveness stays available without storage credentials."""
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert "X-Request-Id" in response.headers


def test_ask_validation_error_envelope(client: TestClient) -> None:
    """Invalid ask bodies produce the unified error JSON."""
    response = client.post("/v1/ask", json={"question": ""})
    assert response.status_code == 422
    body = response.json()
    assert "request_id" in body
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert body["error"]["retryable"] is False


def test_ask_rejects_public_top_k_as_unknown_field(client: TestClient) -> None:
    """Clients cannot tune retrieval coverage via a public top_k field."""
    response = client.post(
        "/v1/ask",
        json={"question": "What is the Team monthly price?", "top_k": 6},
    )
    assert response.status_code == 422


def test_ask_stateless_with_stubbed_pipeline(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stateless ask maps a published answer onto HTTP 200 business status."""

    async def _fake_ask(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        """Return a deterministic abstained AskResult for the stubbed route."""
        return AskResult(
            answer=PublishedAnswer(
                status=AnswerStatus.ABSTAINED,
                grounded=False,
                claims=(),
                unanswered_parts=("p1",),
                clarification_question=None,
                coverage=CoverageSummary(
                    answered_parts=0,
                    total_parts=1,
                    unanswered_part_ids=("p1",),
                ),
            ),
            analysis=None,
            retrieval=None,
            assessment=None,
        )

    monkeypatch.setattr("app.api.routes.ask.ask", _fake_ask)
    response = client.post(
        "/v1/ask",
        json={"question": "How much is the SAML add-on?"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "abstained"
    assert payload["grounded"] is False
    assert payload["coverage"] == "none"


def test_ask_concurrency_limit(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Saturated ask gate returns retryable 429."""

    @asynccontextmanager
    async def _deny():  # type: ignore[no-untyped-def]
        """Raise a concurrency ApiError instead of entering the ask section."""
        raise ApiError(
            "CONCURRENCY_LIMIT",
            ERROR_CONCURRENCY,
            status_code=429,
            retryable=True,
        )
        yield  # pragma: no cover

    app = cast(FastAPI, client.app)
    monkeypatch.setattr(app.state.ask_gate, "acquire", _deny)
    response = client.post("/v1/ask", json={"question": "Thanks"})
    assert response.status_code == 429
    assert response.json()["error"]["retryable"] is True
