"""Emit structured JSON logs without content payloads."""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

_LOGGER = logging.getLogger("rag.structured")


def configure_structured_logging(*, level: int = logging.INFO) -> None:
    """Attach a single JSON stream handler when none is present."""
    if _LOGGER.handlers:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    _LOGGER.addHandler(handler)
    _LOGGER.setLevel(level)
    _LOGGER.propagate = False


def emit_event(
    event: str,
    *,
    level: int = logging.INFO,
    request_id: str | None = None,
    **fields: Any,
) -> None:
    """Write one JSON log line with stable event name and safe fields only."""
    payload: dict[str, Any] = {
        "ts": datetime.now(UTC).isoformat(),
        "level": logging.getLevelName(level),
        "event": event,
    }
    if request_id:
        payload["request_id"] = request_id
    for key, value in fields.items():
        if value is None:
            continue
        # Explicit denylist for content-bearing keys.
        if key.lower() in {
            "question",
            "answer",
            "evidence",
            "transcript",
            "summary",
            "prompt",
            "token",
            "tokens_text",
            "message",
            "body",
        }:
            continue
        payload[key] = value
    configure_structured_logging()
    _LOGGER.log(level, json.dumps(payload, ensure_ascii=False, default=str))


# Prod logs must not carry long provider/user payloads.
_EXCEPTION_LOG_MAX_LEN = 400


def sanitize_exception_text(text: str, *, max_len: int | None = None) -> str:
    """Truncate and strip likely secrets from exception summaries for logs."""
    limit = _EXCEPTION_LOG_MAX_LEN if max_len is None else min(max_len, _EXCEPTION_LOG_MAX_LEN)
    cleaned = " ".join(text.split())
    lowered = cleaned.lower()
    for marker in ("api_key", "authorization", "bearer ", "password", "secret"):
        if marker in lowered:
            return "redacted_provider_error"
    return cleaned[:limit]
