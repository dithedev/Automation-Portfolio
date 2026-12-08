"""Own bounded async connections and explicit schema compatibility checks."""

from alembic.migration import MigrationContext
from sqlalchemy import Connection
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import Settings
from app.domain.errors import SchemaRevisionError
from app.texts.storage import SCHEMA_MISMATCH

EXPECTED_REVISION = "0003_reactivate_retired"


def connection_arguments(settings: Settings) -> dict[str, str | int]:
    """Bind timeouts and a validated search path without interpolating credentials."""
    arguments: dict[str, str | int] = {
        "connect_timeout": settings.database_connect_timeout_seconds,
        "sslmode": settings.postgres_sslmode,
        "options": (
            f"-c search_path={settings.database_schema},pg_catalog "
            "-c timezone=UTC "
            f"-c statement_timeout={settings.database_statement_timeout_ms} "
            f"-c lock_timeout={settings.database_lock_timeout_ms} "
            "-c idle_in_transaction_session_timeout="
            f"{settings.database_idle_transaction_timeout_ms}"
        ),
    }
    if settings.postgres_sslrootcert:
        arguments["sslrootcert"] = settings.postgres_sslrootcert
    return arguments


class Database:
    """Share a bounded engine while creating a separate session per transaction."""

    def __init__(self, settings: Settings) -> None:
        """Create an engine lazily without opening a network connection."""
        self.schema = settings.database_schema
        self.engine: AsyncEngine = create_async_engine(
            settings.database_url,
            pool_pre_ping=True,
            pool_size=settings.database_pool_size,
            max_overflow=settings.database_max_overflow,
            pool_timeout=settings.database_pool_timeout_seconds,
            connect_args=connection_arguments(settings),
            echo=False,
            hide_parameters=True,
        )
        self.sessions: async_sessionmaker[AsyncSession] = async_sessionmaker(
            self.engine,
            expire_on_commit=False,
            autoflush=False,
        )

    async def check_revision(self) -> None:
        """Fail closed for missing, old, or unexpected migration heads."""
        async with self.engine.connect() as connection:
            heads = await connection.run_sync(self._read_heads)
        if heads != (EXPECTED_REVISION,):
            raise SchemaRevisionError(SCHEMA_MISMATCH)

    def _read_heads(self, connection: Connection) -> tuple[str, ...]:
        """Read Alembic's schema-local revision without applying migrations."""
        return MigrationContext.configure(
            connection, opts={"version_table_schema": self.schema}
        ).get_current_heads()

    async def close(self) -> None:
        """Dispose pooled connections when the application or command exits."""
        await self.engine.dispose()
