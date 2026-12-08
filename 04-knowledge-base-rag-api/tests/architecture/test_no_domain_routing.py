"""Reject product-literal keyword routing in understanding and retrieval services."""

import ast
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[2] / "app"
SCOPED = (
    APP_ROOT / "understanding",
    APP_ROOT / "services" / "retrieval.py",
    APP_ROOT / "services" / "query_pipeline.py",
    APP_ROOT / "services" / "ask_pipeline.py",
    APP_ROOT / "services" / "answering.py",
    APP_ROOT / "services" / "evidence.py",
    APP_ROOT / "services" / "verification.py",
    APP_ROOT / "services" / "conversations.py",
    APP_ROOT / "conversation",
    APP_ROOT / "api",
    APP_ROOT / "retrieval",
    APP_ROOT / "validation",
)

# Product-specific literals that must not drive routing decisions.
FORBIDDEN = {
    "refund",
    "flowdesk",
    "team plan",
    "business plan",
    "hubspot",
    "usd 24",
    "usd 240",
}


def _string_constants(source: str) -> list[str]:
    """Collect literal strings from one Python module."""
    values: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            values.append(node.value.lower())
    return values


def test_understanding_and_retrieval_avoid_product_keyword_routing() -> None:
    """Keep effort and search routing free of hardcoded product phrases."""
    files: list[Path] = []
    for target in SCOPED:
        if target.is_dir():
            files.extend(sorted(target.rglob("*.py")))
        elif target.is_file():
            files.append(target)

    violations: list[str] = []
    for path in files:
        relative = path.relative_to(APP_ROOT).as_posix()
        for constant in _string_constants(path.read_text(encoding="utf-8")):
            for banned in FORBIDDEN:
                if banned in constant and "test" not in relative:
                    # Allow documentation-only error messages that do not branch.
                    if relative.startswith("texts/"):
                        continue
                    violations.append(f"{relative}: {banned!r} in {constant!r}")
    assert not violations, "\n".join(violations)
