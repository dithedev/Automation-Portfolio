"""Verify startup revision checks and connection cleanup without a running server."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from app.domain.errors import SchemaRevisionError
from app.main import create_app


@pytest.mark.parametrize("fail_revision", [False, True])
def test_lifespan_checks_revision_and_always_disposes_database(
    monkeypatch: pytest.MonkeyPatch,
    fail_revision: bool,
) -> None:
    """Prevent startup on an incompatible revision and close resources on either path."""
    settings = MagicMock()
    settings.ask_max_active = 4
    settings.ask_queue_size = 8
    settings.ask_queue_timeout_seconds = 5
    settings.qdrant_url = "http://127.0.0.1:6333"
    settings.qdrant_timeout_seconds = 5
    settings.qdrant_api_key = None
    settings.qdrant_upsert_batch_size = 16
    settings.openai_api_key = MagicMock()
    settings.openai_api_key.get_secret_value.return_value = "sk-test"
    settings.embedding_model = "text-embedding-3-small"
    settings.embedding_dimensions = 8
    settings.embedding_batch_size = 8
    settings.embedding_max_input_tokens = 8192
    settings.embedding_max_batch_tokens = 100000
    settings.embedding_max_retries = 0
    settings.openai_timeout_seconds = 5
    settings.demo_spend_cap_usd = 5.0
    settings.monthly_spend_cap_usd = 50.0
    settings.active_openai_model = "gpt-6-luna"
    settings.cors_origin_list = []
    settings.public_mode = False

    database = MagicMock()
    database.check_revision = AsyncMock(
        side_effect=SchemaRevisionError("revision") if fail_revision else None
    )
    database.close = AsyncMock()
    database.sessions = MagicMock()

    qdrant = MagicMock()
    qdrant.close = AsyncMock()
    embeddings = MagicMock()
    embeddings.close = AsyncMock()

    monkeypatch.setattr("app.main.get_settings", MagicMock(return_value=settings))
    monkeypatch.setattr("app.main.Database", MagicMock(return_value=database))
    monkeypatch.setattr("app.main.create_qdrant_client", MagicMock(return_value=qdrant))
    monkeypatch.setattr("app.main.QdrantIndexRepository", MagicMock())
    monkeypatch.setattr("app.main._embedding_service", MagicMock(return_value=embeddings))

    if fail_revision:
        with pytest.raises(SchemaRevisionError), TestClient(create_app()):
            pass
    else:
        with TestClient(create_app()) as client:
            assert client.get("/health").json() == {"status": "ok"}
    database.check_revision.assert_awaited_once()
    database.close.assert_awaited_once()
    if not fail_revision:
        embeddings.close.assert_awaited_once()
        qdrant.close.assert_awaited_once()
