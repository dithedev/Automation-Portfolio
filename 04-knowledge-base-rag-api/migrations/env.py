"""Run explicit migrations through the configured direct Psycopg connection."""

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateSchema

from app.config import Settings
from app.repositories.database import connection_arguments
from app.repositories.tables import metadata

settings = Settings()
if schema_override := context.config.attributes.get("schema"):
    settings = Settings.model_validate(
        {**settings.model_dump(), "database_schema": schema_override}
    )


def include_name(name: str | None, type_: str, parent_names: object) -> bool:
    """Exclude only Alembic's own bookkeeping table from metadata comparisons."""
    del parent_names
    return not (type_ == "table" and name == "alembic_version")


def run_migrations() -> None:
    """Migrate one dedicated schema; never log connection URLs or parameter values."""
    if context.is_offline_mode():
        context.configure(
            url=settings.migration_database_url,
            target_metadata=metadata,
            literal_binds=True,
            version_table_schema=settings.database_schema,
        )
        with context.begin_transaction():
            context.execute(CreateSchema(settings.database_schema, if_not_exists=True))
            context.execute(f'SET search_path TO "{settings.database_schema}", pg_catalog')
            context.run_migrations()
        return
    engine = create_engine(
        settings.migration_database_url,
        poolclass=NullPool,
        connect_args=connection_arguments(settings),
        hide_parameters=True,
    )
    try:
        with engine.begin() as connection:
            connection.execute(CreateSchema(settings.database_schema, if_not_exists=True))
            connection.exec_driver_sql(
                f'SET search_path TO "{settings.database_schema}", pg_catalog'
            )
            connection.dialect.default_schema_name = settings.database_schema
            context.configure(
                connection=connection,
                target_metadata=metadata,
                version_table_schema=settings.database_schema,
                compare_type=True,
                include_name=include_name,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


run_migrations()
