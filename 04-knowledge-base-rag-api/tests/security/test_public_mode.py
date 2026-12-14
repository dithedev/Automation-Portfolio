"""Public-mode and CORS settings reject unsafe demo configurations."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Settings


def test_public_mode_forbids_debug_trace_dir() -> None:
    """Local QA/debug sidecar paths are rejected when public_mode is enabled."""
    with pytest.raises(ValidationError):
        Settings(public_mode=True, debug_trace_dir="tmp/traces")


def test_resolve_debug_trace_dir_empty_in_public_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Legacy MANUAL_QA_TRACE_DIR must not write sidecars when public_mode is on."""
    from app.observability.ask_request_context import resolve_debug_trace_dir

    monkeypatch.setenv("MANUAL_QA_TRACE_DIR", "tmp/qa-traces")
    monkeypatch.setenv("DEBUG_TRACE_DIR", "tmp/qa-traces")

    class _Public:
        """Minimal settings stub for public_mode debug-trace resolution."""

        public_mode = True
        debug_trace_dir = ""

    monkeypatch.setattr("app.config.get_settings", lambda: _Public())
    assert resolve_debug_trace_dir() == ""


def test_optional_client_id_required_in_public_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """public_mode rejects missing X-Client-Id instead of local-demo-client."""
    from types import SimpleNamespace

    from app.api.deps import optional_client_id
    from app.api.errors import ApiError

    monkeypatch.delenv("DEBUG_TRACE_DIR", raising=False)
    monkeypatch.delenv("MANUAL_QA_TRACE_DIR", raising=False)
    monkeypatch.delenv("debug_trace_dir", raising=False)
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(settings=Settings(public_mode=True, debug_trace_dir=""))
        )
    )
    with pytest.raises(ApiError) as caught:
        optional_client_id(request, x_client_id=None)  # type: ignore[arg-type]
    assert caught.value.status_code == 400
    assert optional_client_id(request, x_client_id="tenant-a") == "tenant-a"  # type: ignore[arg-type]


def test_cors_defaults_to_same_origin() -> None:
    """Empty CORS origins means same-origin only (no wildcard middleware list)."""
    settings = Settings(cors_origins="")
    assert settings.cors_origin_list == []


def test_quality_profile_sol_is_non_default() -> None:
    """Core default stays Luna; Sol is an explicit quality_profile opt-in."""
    settings = Settings()
    assert settings.quality_profile == "luna"
    assert "luna" in settings.active_openai_model
    sol = Settings(quality_profile="sol")
    assert "sol" in sol.active_openai_model
