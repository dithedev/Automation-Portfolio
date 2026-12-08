"""Unit tests for demo/monthly spend-cap enforcement."""

from pathlib import Path

import pytest

from app.cost.spend import SpendCapExceededError, SpendTracker
from app.evaluation.usage import TokenUsage


def test_spend_tracker_blocks_when_demo_cap_exceeded() -> None:
    """Recording usage beyond the demo cap raises SpendCapExceededError."""
    root = Path(__file__).resolve().parents[2]
    tracker = SpendTracker.from_settings(
        demo_cap_usd=0.000001,
        monthly_cap_usd=100.0,
        default_model_id="gpt-6-luna",
        pricing_path=str(root / "app" / "cost" / "pricing.yaml"),
    )
    usage = TokenUsage(input_tokens=10_000, output_tokens=10_000)
    with pytest.raises(SpendCapExceededError):
        tracker.record(usage)


def test_preflight_rejects_when_already_at_cap() -> None:
    """Preflight fails once the tracker is already saturated."""
    root = Path(__file__).resolve().parents[2]
    tracker = SpendTracker.from_settings(
        demo_cap_usd=0.0,
        monthly_cap_usd=0.0,
        default_model_id="gpt-6-luna",
        pricing_path=str(root / "app" / "cost" / "pricing.yaml"),
    )
    # Zero caps mean unlimited; use tiny positive demo cap then force spend.
    tracker.demo_cap_usd = 0.0000001
    tracker._demo_spent = 1.0  # noqa: SLF001 - unit saturation
    with pytest.raises(SpendCapExceededError):
        tracker.reserve_preflight()
