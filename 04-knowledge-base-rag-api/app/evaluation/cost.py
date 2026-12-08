"""Estimate USD cost from token usage and a dated pricing snapshot."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from app.evaluation.usage import TokenUsage


@dataclass(frozen=True, slots=True)
class ModelRates:
    """USD prices per 1M tokens for one model id."""

    model_id: str
    input_per_million: float
    output_per_million: float
    reasoning_per_million: float = 0.0
    cached_input_per_million: float = 0.0


@dataclass(frozen=True, slots=True)
class PricingSnapshot:
    """Dated pricing used for reproducible cost reports."""

    as_of: str
    currency: str
    models: dict[str, ModelRates]
    targets: dict[str, float]


@dataclass(frozen=True, slots=True)
class CostEstimate:
    """Estimated USD for one request or call aggregate."""

    usd: float
    model_id: str
    usage: TokenUsage


def load_pricing(path: Path) -> PricingSnapshot:
    """Load a dated pricing YAML (runtime: app/cost/pricing.yaml; eval may use its own)."""
    payload: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    models: dict[str, ModelRates] = {}
    for raw in payload.get("models") or []:
        rates = ModelRates(
            model_id=str(raw["model_id"]),
            input_per_million=float(raw["input_per_million"]),
            output_per_million=float(raw["output_per_million"]),
            reasoning_per_million=float(raw.get("reasoning_per_million") or 0.0),
            cached_input_per_million=float(raw.get("cached_input_per_million") or 0.0),
        )
        models[rates.model_id] = rates
    targets = {str(k): float(v) for k, v in (payload.get("cost_targets_usd") or {}).items()}
    return PricingSnapshot(
        as_of=str(payload.get("as_of") or ""),
        currency=str(payload.get("currency") or "USD"),
        models=models,
        targets=targets,
    )


def estimate_cost(
    usage: TokenUsage,
    *,
    model_id: str,
    pricing: PricingSnapshot,
) -> CostEstimate:
    """Convert token usage into a USD estimate using the snapshot rates."""
    rates = pricing.models.get(model_id)
    if rates is None:
        # Fall back to the first configured model when ids drift.
        if not pricing.models:
            return CostEstimate(usd=0.0, model_id=model_id, usage=usage)
        rates = next(iter(pricing.models.values()))
        model_id = rates.model_id
    cached = min(max(0, usage.cached_tokens), max(0, usage.input_tokens))
    billable_input = max(0, usage.input_tokens - cached)
    usd = (
        billable_input * rates.input_per_million
        + cached * rates.cached_input_per_million
        + max(0, usage.output_tokens) * rates.output_per_million
        + max(0, usage.reasoning_tokens) * rates.reasoning_per_million
    ) / 1_000_000.0
    return CostEstimate(usd=usd, model_id=model_id, usage=usage)


def mean_cost(estimates: list[CostEstimate]) -> float:
    """Return the arithmetic mean USD across estimates."""
    if not estimates:
        return 0.0
    return sum(item.usd for item in estimates) / len(estimates)
