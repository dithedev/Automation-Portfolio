"""Verify asynchronous SQLAlchemy behavior against a real PostgreSQL server."""

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.config import get_settings

pytestmark = pytest.mark.compatibility


def _create_engine() -> AsyncEngine:
    """Create a bounded async engine for PostgreSQL compatibility checks."""
    settings = get_settings()

    return create_async_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_size=1,
        max_overflow=0,
        pool_timeout=settings.database_connect_timeout_seconds,
        connect_args={
            "connect_timeout": settings.database_connect_timeout_seconds,
        },
    )


@pytest.mark.asyncio
async def test_async_connection_identity_and_transaction_rollback() -> None:
    """Verify server identity, parameter binding, and rollback semantics."""
    settings = get_settings()
    engine = _create_engine()

    try:
        async with engine.connect() as connection:
            identity_result = await connection.execute(
                text(
                    """
                    SELECT
                        current_database(),
                        current_user,
                        current_setting('TimeZone')
                    """
                )
            )
            database_name, database_user, timezone = identity_result.one()

            assert database_name == settings.postgres_db
            assert database_user == settings.postgres_user
            assert timezone in {"UTC", "Etc/UTC"}

            await connection.execute(
                text(
                    """
                    CREATE TEMPORARY TABLE compatibility_transaction_probe (
                        value INTEGER NOT NULL
                    ) ON COMMIT PRESERVE ROWS
                    """
                )
            )
            await connection.commit()

            transaction = await connection.begin()
            await connection.execute(
                text(
                    """
                    INSERT INTO compatibility_transaction_probe (value)
                    VALUES (:value)
                    """
                ),
                {"value": 7},
            )
            await transaction.rollback()

            stored_count = await connection.scalar(
                text(
                    """
                    SELECT COUNT(*)
                    FROM compatibility_transaction_probe
                    """
                )
            )

            assert stored_count == 0
    finally:
        await engine.dispose()
