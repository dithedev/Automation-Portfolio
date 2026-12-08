"""Verify validation and construction rules for application settings."""

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.constants import (
    EMBEDDING_DIMENSIONS,
    EMBEDDING_MODEL_NAME,
    OPENAI_MODEL_NAME,
)


def _valid_settings(**overrides: str | int | None) -> Settings:
    """Build isolated settings from valid values and optional test overrides."""
    values: dict[str, str | int | None] = {
        "postgres_host": "database.internal",
        "postgres_port": 5432,
        "postgres_db": "knowledge_base",
        "postgres_user": "application_user",
        "postgres_password": "test-password",
        "database_connect_timeout_seconds": 5,
        "qdrant_url": "http://qdrant.internal:6333",
        "qdrant_timeout_seconds": 5,
        "openai_api_key": "test-openai-key",
        "openai_model": OPENAI_MODEL_NAME,
        "openai_timeout_seconds": 30,
        "embedding_model": EMBEDDING_MODEL_NAME,
        "embedding_dimensions": EMBEDDING_DIMENSIONS,
    }
    values.update(overrides)

    return Settings.model_validate(values)


def test_settings_accept_valid_storage_and_model_configuration() -> None:
    """Preserve explicitly configured endpoints, models, dimensions, and timeouts."""
    settings = _valid_settings(
        postgres_port=5544,
        database_connect_timeout_seconds=9,
        qdrant_timeout_seconds=12,
        openai_timeout_seconds=45,
    )

    assert settings.postgres_host == "database.internal"
    assert settings.postgres_port == 5544
    assert settings.database_connect_timeout_seconds == 9
    assert str(settings.qdrant_url) == "http://qdrant.internal:6333/"
    assert settings.qdrant_timeout_seconds == 12
    assert settings.openai_model == OPENAI_MODEL_NAME
    assert settings.openai_timeout_seconds == 45
    assert settings.embedding_model == EMBEDDING_MODEL_NAME
    assert settings.embedding_dimensions == EMBEDDING_DIMENSIONS


def test_database_url_preserves_special_characters_in_password() -> None:
    """Keep credentials intact when constructing the SQLAlchemy URL."""
    password = "p@ss:/?#[]"
    settings = _valid_settings(postgres_password=password)

    database_url = settings.database_url

    assert database_url.drivername == "postgresql+psycopg"
    assert database_url.username == "application_user"
    assert database_url.password == password
    assert database_url.host == "database.internal"
    assert database_url.port == 5432
    assert database_url.database == "knowledge_base"


def test_openai_api_key_is_required() -> None:
    """Reject missing or blank OpenAI credentials (no offline Fake fallback)."""
    with pytest.raises(ValidationError):
        _valid_settings(openai_api_key=None)
    with pytest.raises(ValidationError):
        _valid_settings(openai_api_key="")
    with pytest.raises(ValidationError):
        _valid_settings(openai_api_key="   ")


def test_settings_preserves_explicit_openai_api_key() -> None:
    """Retain provider credentials when real API access is explicitly configured."""
    settings = _valid_settings(openai_api_key="test-openai-key")

    assert settings.openai_api_key.get_secret_value() == "test-openai-key"


def test_settings_reject_non_http_qdrant_url() -> None:
    """Reject endpoints that the Qdrant HTTP client cannot use."""
    with pytest.raises(ValidationError):
        _valid_settings(qdrant_url="ftp://qdrant.internal")


@pytest.mark.parametrize("timeout", [0, 61])
def test_settings_reject_qdrant_timeout_outside_supported_range(timeout: int) -> None:
    """Reject Qdrant timeouts outside the configured operational bound."""
    with pytest.raises(ValidationError):
        _valid_settings(qdrant_timeout_seconds=timeout)


@pytest.mark.parametrize("timeout", [0, 61])
def test_settings_reject_database_timeout_outside_supported_range(timeout: int) -> None:
    """Reject database timeouts outside the configured operational bound."""
    with pytest.raises(ValidationError):
        _valid_settings(database_connect_timeout_seconds=timeout)


@pytest.mark.parametrize("timeout", [0, 121])
def test_settings_reject_openai_timeout_outside_supported_range(timeout: int) -> None:
    """Reject provider timeouts outside the configured operational bound."""
    with pytest.raises(ValidationError):
        _valid_settings(openai_timeout_seconds=timeout)


@pytest.mark.parametrize("port", [0, 65536])
def test_settings_reject_invalid_postgres_port(port: int) -> None:
    """Reject values outside the valid TCP port range."""
    with pytest.raises(ValidationError):
        _valid_settings(postgres_port=port)


@pytest.mark.parametrize("dimensions", [0, EMBEDDING_DIMENSIONS + 1])
def test_settings_reject_invalid_embedding_dimensions(dimensions: int) -> None:
    """Reject vector sizes outside the selected embedding model's supported range."""
    with pytest.raises(ValidationError):
        _valid_settings(embedding_dimensions=dimensions)
