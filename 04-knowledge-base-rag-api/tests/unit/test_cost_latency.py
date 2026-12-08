"""Unit tests for cost estimation and latency percentiles."""

from pathlib import Path

import pytest

from app.evaluation.cost import estimate_cost, load_pricing, mean_cost
from app.evaluation.performance import run_benchmark
from app.evaluation.usage import TokenUsage, percentile, summarize_latencies


def test_percentile_and_latency_summary() -> None:
    """Nearest-rank percentiles match expected mid and high values."""
    values = [10.0, 20.0, 30.0, 40.0, 50.0]
    assert percentile(values, 50) == 30.0
    assert percentile(values, 95) == 48.0
    summary = summarize_latencies(values)
    assert summary["p50_ms"] == 30.0
    assert summary["max_ms"] == 50.0
    assert summary["count"] == 5.0


def test_cost_estimator_uses_pricing_snapshot() -> None:
    """USD estimate multiplies tokens by per-million rates from performance.yaml."""
    root = Path(__file__).resolve().parents[2]
    pricing = load_pricing(root / "eval" / "performance.yaml")
    usage = TokenUsage(input_tokens=1_000_000, output_tokens=1_000_000, reasoning_tokens=0)
    estimate = estimate_cost(usage, model_id="gpt-6-luna", pricing=pricing)
    rates = pricing.models["gpt-6-luna"]
    expected = rates.input_per_million + rates.output_per_million
    assert abs(estimate.usd - expected) < 1e-9
    assert mean_cost([estimate, estimate]) == estimate.usd
    assert pricing.targets["simple_mean"] == 0.0025


@pytest.mark.asyncio
async def test_benchmark_mix_aggregates_sixty_samples() -> None:
    """Warm mix runs 60 asks and reports means plus latency percentiles."""
    root = Path(__file__).resolve().parents[2]
    pricing = load_pricing(root / "eval" / "performance.yaml")

    async def _ask(question: str) -> tuple[TokenUsage, float, str]:
        """Return deterministic usage for offline benchmark aggregation."""
        del question
        return TokenUsage(input_tokens=100, output_tokens=50), 0.0, "answered"

    report = await run_benchmark(
        _ask,
        pricing=pricing,
        model_id="gpt-6-luna",
        questions={
            "simple": ["q"] * 25,
            "complex": ["q"] * 20,
            "session": ["q"] * 15,
        },
    )
    assert len(report.samples) == 60
    assert report.latency["overall"]["count"] == 60.0
    assert report.overall_mean_cost >= 0.0
