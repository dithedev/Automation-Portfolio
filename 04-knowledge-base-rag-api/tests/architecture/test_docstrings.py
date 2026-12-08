"""Enforce meaningful docstrings across the project's Python source files."""

import ast
from collections.abc import Iterator
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SOURCE_DIRECTORIES = (
    PROJECT_ROOT / "app",
    PROJECT_ROOT / "tests",
    PROJECT_ROOT / "scripts",
)
MINIMUM_DOCSTRING_LENGTH = 20
PLACEHOLDER_DOCSTRINGS = {
    "...",
    "docstring",
    "fixme",
    "placeholder",
    "todo",
}

type DocumentedNode = ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef


def _iter_python_files() -> Iterator[Path]:
    """Yield Python files from every source directory that currently exists."""
    for directory in SOURCE_DIRECTORIES:
        if directory.exists():
            yield from sorted(directory.rglob("*.py"))


def _iter_documented_nodes(tree: ast.Module) -> Iterator[DocumentedNode]:
    """Yield syntax nodes that must contain meaningful documentation."""
    for node in ast.walk(tree):
        if isinstance(
            node,
            ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef,
        ):
            yield node


def _describe_node(node: DocumentedNode) -> str:
    """Return a readable name for a module, class, function, or method."""
    if isinstance(node, ast.Module):
        return "module"

    return f"{type(node).__name__} {node.name!r} at line {node.lineno}"


def _validate_docstring(node: DocumentedNode) -> str | None:
    """Return an explanation when a node has no meaningful docstring."""
    docstring = ast.get_docstring(node, clean=True)

    if docstring is None:
        return "docstring is missing"

    normalized_docstring = " ".join(docstring.split())

    if len(normalized_docstring) < MINIMUM_DOCSTRING_LENGTH:
        return f"docstring is shorter than {MINIMUM_DOCSTRING_LENGTH} characters"

    if normalized_docstring.casefold() in PLACEHOLDER_DOCSTRINGS:
        return "docstring contains placeholder text"

    return None


def test_python_sources_have_meaningful_docstrings() -> None:
    """Require useful documentation for modules, classes, and callables."""
    violations: list[str] = []

    for path in _iter_python_files():
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        relative_path = path.relative_to(PROJECT_ROOT)

        for node in _iter_documented_nodes(tree):
            problem = _validate_docstring(node)

            if problem is not None:
                description = _describe_node(node)
                violations.append(f"{relative_path}: {description}: {problem}")

    assert not violations, "Docstring violations:\n" + "\n".join(violations)
