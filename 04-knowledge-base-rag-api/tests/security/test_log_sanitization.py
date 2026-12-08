"""Assert structured logs never carry content payloads."""

from __future__ import annotations

import json
import logging

import pytest

from app.constants import EVENT_ASK_FINISHED, EVENT_ASK_STARTED
from app.observability.logging import emit_event, sanitize_exception_text


def test_emit_event_drops_content_keys(capsys: pytest.CaptureFixture[str]) -> None:
    """Question/answer/evidence keys must be stripped from JSON log lines."""
    # Rebind after other tests may have attached a stale StreamHandler.
    logging.getLogger("rag.structured").handlers.clear()
    emit_event(
        EVENT_ASK_STARTED,
        request_id="rid-1",
        question="SECRET_QUESTION_TEXT",
        answer="SECRET_ANSWER_TEXT",
        evidence="SECRET_EVIDENCE",
        status="started",
    )
    emit_event(
        EVENT_ASK_FINISHED,
        request_id="rid-1",
        status="answered",
        duration_ms=12.5,
        transcript="SECRET_TRANSCRIPT",
    )
    captured = capsys.readouterr().out
    assert "SECRET_QUESTION_TEXT" not in captured
    assert "SECRET_ANSWER_TEXT" not in captured
    assert "SECRET_EVIDENCE" not in captured
    assert "SECRET_TRANSCRIPT" not in captured
    lines = [line for line in captured.splitlines() if line.strip().startswith("{")]
    assert lines
    payload = json.loads(lines[0])
    assert payload["event"] == EVENT_ASK_STARTED
    assert "question" not in payload


def test_sanitize_exception_redacts_secrets() -> None:
    """Exception text containing credential markers is replaced."""
    assert sanitize_exception_text("invalid api_key sk-test") == "redacted_provider_error"
    assert "timeout" in sanitize_exception_text("provider timeout after 30s")
