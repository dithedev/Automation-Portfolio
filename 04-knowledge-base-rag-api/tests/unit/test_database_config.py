"""Verify bounded storage settings and credential-safe engine construction."""

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.repositories.database import Database, connection_arguments


def _settings(**values: object) -> Settings:
    """Create database configuration independently of the developer's environment."""
    return Settings.model_validate(
        {"postgres_db": "kb", "postgres_user": "kb", "postgres_password": "test@:/?#", **values}
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("database_schema", "rag; DROP SCHEMA public"),
        ("database_schema", "public.any"),
        ("database_pool_size", 0),
        ("database_max_overflow", -1),
        ("database_pool_timeout_seconds", 0),
        ("database_statement_timeout_ms", 0),
        ("database_lock_timeout_ms", 0),
        ("database_idle_transaction_timeout_ms", 0),
        ("postgres_sslmode", "prefer"),
    ],
)
def test_database_settings_reject_unsafe_or_unbounded_values(field: str, value: object) -> None:
    """Reject invalid search paths, timeouts, capacities, and ambiguous SSL behavior."""
    with pytest.raises(ValidationError):
        _settings(**{field: value})


def test_migration_url_keeps_special_characters_and_direct_credentials() -> None:
    """Build separate migration credentials without rewriting escaped password text."""
    settings = _settings(
        migration_postgres_host="direct.internal",
        migration_postgres_password="m@:/?#",
        migration_postgres_user="migrator",
    )
    assert settings.database_url.password == "test@:/?#"
    assert settings.migration_database_url.host == "direct.internal"
    assert settings.migration_database_url.password == "m@:/?#"
    assert settings.migration_database_url.username == "migrator"


def test_engine_hides_parameters_and_connection_options_bound_timeouts() -> None:
    """Verify lazy initialization does not contact storage or expose transcript SQL."""
    settings = _settings(postgres_sslmode="verify-full", postgres_sslrootcert="root.pem")
    database = Database(settings)
    assert database.engine.sync_engine.hide_parameters
    assert not database.engine.echo
    arguments = connection_arguments(settings)
    assert arguments["sslmode"] == "verify-full"
    assert arguments["sslrootcert"] == "root.pem"
    assert "statement_timeout=10000" in str(arguments["options"])
    assert "search_path=rag,pg_catalog" in str(arguments["options"])
