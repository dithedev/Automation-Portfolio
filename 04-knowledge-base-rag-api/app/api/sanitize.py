"""Sanitize canonical source text before returning it over HTTP."""

from __future__ import annotations

import html
import re

_SCRIPT = re.compile(r"<\s*script\b[^>]*>.*?<\s*/\s*script\s*>", re.IGNORECASE | re.DOTALL)
_ON_ATTR = re.compile(r"\son\w+\s*=\s*(['\"]).*?\1", re.IGNORECASE | re.DOTALL)
_JS_URL = re.compile(r"javascript:", re.IGNORECASE)


def sanitize_markdown(text: str) -> str:
    """Strip executable HTML constructs while preserving markdown structure."""
    cleaned = _SCRIPT.sub("", text)
    cleaned = _ON_ATTR.sub("", cleaned)
    cleaned = _JS_URL.sub("", cleaned)
    return cleaned


def sanitize_plain(text: str) -> str:
    """Escape HTML entities for plain-text rendering."""
    return html.escape(sanitize_markdown(text), quote=True)
