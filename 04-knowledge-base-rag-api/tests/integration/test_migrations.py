"""Verify reversible migrations, model agreement, and revision failures in isolation."""

import asyncio
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from app.config import get_settings
from app.domain.errors import SchemaRevisionError
from app.repositories.database import Database
from tests.integration.conftest import execute_probe, migrate

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_revision_mismatch_and_missing_revision_fail_closed(database: Database) -> None:
    """Reject old, unexpected, and absent revision metadata without migrating it."""
    await execute_probe(database, "UPDATE alembic_version SET version_num='unexpected'")
    with pytest.raises(SchemaRevisionError):
        await database.check_revision()
    await execute_probe(database, "DELETE FROM alembic_version")
    with pytest.raises(SchemaRevisionError):
        await database.check_revision()


async def test_upgrade_downgrade_upgrade_and_metadata_agreement(database: Database) -> None:
    """Round-trip one disposable schema and confirm metadata has no pending changes."""
    settings = get_settings().model_copy(update={"database_schema": database.schema})
    await database.close()
    await asyncio.to_thread(migrate, settings, "base", downgrade=True)
    async with database.engine.connect() as connection:
        count = await connection.scalar(
            text(
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_schema=:schema AND table_name <> 'alembic_version'"
            ),
            {"schema": database.schema},
        )
        assert count == 0
    with pytest.raises(SchemaRevisionError):
        await database.check_revision()
    await database.close()
    await asyncio.to_thread(migrate, settings)
    await database.check_revision()
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    config.attributes["schema"] = database.schema
    await asyncio.to_thread(command.check, config)
