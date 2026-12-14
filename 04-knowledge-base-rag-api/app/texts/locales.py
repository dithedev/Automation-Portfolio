"""Load locale JSON maps kept in sync with app/web/locales (UI canon)."""

from __future__ import annotations

import json
from functools import lru_cache
from importlib.resources import files
from typing import Any


@lru_cache(maxsize=8)
def load_locale(language: str) -> dict[str, str]:
    """Load flattened locale strings for ``language``, falling back to English."""
    code = (language or "en").lower().split("-", 1)[0]
    package = files("app.texts").joinpath("locales")
    path = package.joinpath(f"{code}.json")
    if not path.is_file():
        path = package.joinpath("en.json")
    raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return {str(key): str(value) for key, value in raw.items()}


def locale_string(language: str, key: str, default: str = "") -> str:
    """Return one locale string by ``key``, with English then ``default`` fallback."""
    bundle = load_locale(language)
    if key in bundle:
        return bundle[key]
    return load_locale("en").get(key, default)
