"""Request-scoped side channel for ask deadline cleanup and latency snapshots.

Bound for the lifetime of one HTTP /v1/ask so cancel/timeout handlers can emit
stage evidence and (only after confirmed finish) session revision without
requiring a successful ConversationService return value.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from app.observability.latency import LatencyRecorder, LatencyTrace


@dataclass(slots=True)
class AskRequestSideChannel:
    """Mutable bag filled by ConversationService / ask_pipeline during one ask."""

    latency_recorder: LatencyRecorder | None = None
    session_id: UUID | None = None
    session_revision: int | None = None
    cleanup_confirmed: bool = False
    reserved_turn_id: UUID | None = None
    last_latency_trace: LatencyTrace | None = None
    extra: dict[str, Any] = field(default_factory=dict)


_ask_side_channel: ContextVar[AskRequestSideChannel | None] = ContextVar(
    "rag_ask_request_side_channel",
    default=None,
)


def begin_ask_side_channel() -> AskRequestSideChannel:
    """Create and bind a fresh side channel for the current ask request."""
    channel = AskRequestSideChannel()
    _ask_side_channel.set(channel)
    return channel


def get_ask_side_channel() -> AskRequestSideChannel | None:
    """Return the active ask side channel when bound."""
    return _ask_side_channel.get()


def clear_ask_side_channel() -> None:
    """Clear the ask side channel for the current task."""
    _ask_side_channel.set(None)


def resolve_debug_trace_dir() -> str:
    """Return opt-in local debug sidecar directory, or empty when disabled.

    Reads Settings.debug_trace_dir (env DEBUG_TRACE_DIR; legacy MANUAL_QA_TRACE_DIR
    alias). Live env is checked so sidecars can be enabled without recycling the
    cached Settings object; production leaves the path unset. Always empty when
    ``public_mode`` is enabled so env cannot bypass the Settings forbid.
    """
    import os

    try:
        from app.config import get_settings

        if get_settings().public_mode:
            return ""
        configured = get_settings().debug_trace_dir.strip()
    except Exception:
        configured = ""
    live = (
        os.environ.get("DEBUG_TRACE_DIR", "").strip()
        or os.environ.get("MANUAL_QA_TRACE_DIR", "").strip()
    )
    return live or configured


def persist_latency_snapshot(
    *,
    request_id: str,
    trace: LatencyTrace,
    reason: str,
) -> None:
    """Emit latency telemetry; optionally write a local debug sidecar when enabled."""
    import json
    from pathlib import Path

    from app.observability.logging import emit_event

    payload = {
        "request_id": request_id,
        "reason": reason,
        "latency": trace.to_telemetry_dict(),
    }
    emit_event(
        "ask_latency_snapshot",
        request_id=request_id,
        reason=reason,
        stage_count=len(trace.stages),
        last_stage=(trace.stages[-1].stage.value if trace.stages else None),
        last_outcome=(trace.stages[-1].outcome.value if trace.stages else None),
        level=40 if reason == "request_deadline" else 20,
    )
    trace_dir = resolve_debug_trace_dir()
    if not trace_dir or not request_id:
        return
    try:
        out = Path(trace_dir)
        if "tmp" not in {part.lower() for part in out.resolve().parts}:
            return
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{request_id}.latency.json").write_text(
            json.dumps(payload, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass
