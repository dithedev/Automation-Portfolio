"""Create a disposable dedicated schema for each real PostgreSQL integration test."""

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest_asyncio
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.schema import DropSchema

from app.config import Settings, get_settings
from app.repositories.database import Database, connection_arguments

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def migrate(settings: Settings, revision: str = "head", *, downgrade: bool = False) -> None:
    """Apply migrations to a random test schema through the direct connection."""
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.attributes["schema"] = settings.database_schema
    if downgrade:
        command.downgrade(config, revision)
    else:
        command.upgrade(config, revision)


def drop_schema(settings: Settings) -> None:
    """Remove only the random schema owned by this test, even after a failed migration."""
    assert settings.database_schema.startswith("test_")
    engine = create_engine(
        settings.migration_database_url,
        connect_args=connection_arguments(settings),
        hide_parameters=True,
    )
    try:
        with engine.begin() as connection:
            connection.execute(DropSchema(settings.database_schema, cascade=True, if_exists=True))
    finally:
        engine.dispose()


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    """Fail visibly when PostgreSQL is unavailable; never skip the integration gate."""
    settings = get_settings().model_copy(
        update={"database_schema": f"test_{uuid4().hex}", "database_pool_size": 3}
    )
    database = Database(settings)
    try:
        await asyncio.to_thread(migrate, settings)
        await database.check_revision()
        yield database
    finally:
        await database.close()
        await asyncio.to_thread(drop_schema, settings)


async def execute_probe(database: Database, sql: str, **parameters: object) -> None:
    """Attempt direct storage corruption exclusively inside integration tests."""
    async with database.engine.begin() as connection:
        await connection.execute(text(sql), parameters)
