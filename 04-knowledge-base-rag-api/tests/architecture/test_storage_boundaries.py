"""Enforce repository ownership of SQLAlchemy queries and external storage clients."""

import ast
from pathlib import Path

import pytest

APP_ROOT = Path(__file__).resolve().parents[2] / "app"
STORAGE_ROOTS = {"sqlalchemy", "psycopg", "psycopg2", "asyncpg", "qdrant_client"}
INTERNAL_MAPPINGS = {"app.repositories.tables", "app.repositories.base"}


def _violations(source: str, relative_path: str) -> list[str]:
    """Reject storage access outside repositories, including aliased query imports."""
    if relative_path.startswith("repositories/"):
        return []
    violations: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if (
                relative_path == "config.py"
                and module == "sqlalchemy.engine"
                and all(alias.name == "URL" for alias in node.names)
            ):
                continue
            if (
                relative_path == "api/errors.py"
                and module == "sqlalchemy.exc"
                and {alias.name for alias in node.names} <= {"DBAPIError", "OperationalError"}
            ):
                continue
            modules = [module]
            if module == "app.repositories" and any(
                alias.name in {"tables", "base"} for alias in node.names
            ):
                violations.append(f"{relative_path}:{node.lineno}: internal mappings")
        else:
            modules = []
        for module in modules:
            if module.split(".")[0] in STORAGE_ROOTS or module in INTERNAL_MAPPINGS:
                violations.append(f"{relative_path}:{getattr(node, 'lineno', 0)}: {module}")
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr
            in {"execute", "exec_driver_sql", "scalar", "scalars", "query", "run_sync"}
        ):
            violations.append(f"{relative_path}:{node.lineno}: direct storage call")
    return violations


def test_application_storage_access_stays_in_repositories() -> None:
    """Reject ORM queries and storage SDK access in current and future services."""
    violations = [
        issue
        for path in sorted(APP_ROOT.rglob("*.py"))
        for issue in _violations(
            path.read_text(encoding="utf-8"), path.relative_to(APP_ROOT).as_posix()
        )
    ]
    assert not violations, "\n".join(violations)


@pytest.mark.parametrize(
    "source",
    [
        "import sqlalchemy as db",
        "from sqlalchemy import select as fetch",
        "from psycopg import AsyncConnection",
        "import qdrant_client",
        "from app.repositories.tables import chunks",
        "from app.repositories import tables",
        "session.execute(statement)",
        "connection.exec_driver_sql(sql)",
    ],
)
def test_boundary_detector_rejects_direct_storage_access(source: str) -> None:
    """Prove the architectural rule actually catches representative violations."""
    assert _violations(source, "services/example.py")
