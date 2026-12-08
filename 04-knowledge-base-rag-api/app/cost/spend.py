"""Enforce demo and monthly estimated-USD spend caps for real-provider asks."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field

from app.evaluation.cost import CostEstimate, PricingSnapshot, estimate_cost, load_pricing
from app.evaluation.usage import TokenUsage


@dataclass(slots=True)
class SpendTracker:
    """Accumulate estimated USD spend in-process for demo/monthly caps."""

    demo_cap_usd: float
    monthly_cap_usd: float
    pricing: PricingSnapshot
    default_model_id: str
    _demo_spent: float = 0.0
    _monthly_spent: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    @classmethod
    def from_settings(
        cls,
        *,
        demo_cap_usd: float,
        monthly_cap_usd: float,
        default_model_id: str,
        pricing_path: str | None = None,
    ) -> SpendTracker:
        """Load pricing snapshot and build a tracker for the app lifespan."""
        from pathlib import Path

        path = (
            Path(pricing_path)
            if pricing_path
            else Path(__file__).resolve().with_name("pricing.yaml")
        )
        pricing = load_pricing(path)
        return cls(
            demo_cap_usd=max(0.0, demo_cap_usd),
            monthly_cap_usd=max(0.0, monthly_cap_usd),
            pricing=pricing,
            default_model_id=default_model_id,
        )

    @property
    def demo_spent(self) -> float:
        """Return estimated demo USD spent so far."""
        with self._lock:
            return self._demo_spent

    @property
    def monthly_spent(self) -> float:
        """Return estimated monthly USD spent so far."""
        with self._lock:
            return self._monthly_spent

    def would_exceed(self, estimate_usd: float) -> bool:
        """Return True when recording this estimate would breach either cap."""
        with self._lock:
            if self.demo_cap_usd > 0 and self._demo_spent + estimate_usd > self.demo_cap_usd:
                return True
            if (
                self.monthly_cap_usd > 0
                and self._monthly_spent + estimate_usd > self.monthly_cap_usd
            ):
                return True
            return False

    def estimate(self, usage: TokenUsage, *, model_id: str | None = None) -> CostEstimate:
        """Estimate USD for one usage blob."""
        return estimate_cost(
            usage,
            model_id=model_id or self.default_model_id,
            pricing=self.pricing,
        )

    def reserve_preflight(self, *, minimum_usd: float = 0.0001) -> None:
        """Reject asks when already at or over a configured cap."""
        if self.would_exceed(minimum_usd):
            raise SpendCapExceededError(self.demo_spent, self.monthly_spent)

    def record(self, usage: TokenUsage, *, model_id: str | None = None) -> CostEstimate:
        """Add estimated cost after a successful real-provider attempt."""
        estimate = self.estimate(usage, model_id=model_id)
        with self._lock:
            projected_demo = self._demo_spent + estimate.usd
            projected_monthly = self._monthly_spent + estimate.usd
            if self.demo_cap_usd > 0 and projected_demo > self.demo_cap_usd:
                raise SpendCapExceededError(self._demo_spent, self._monthly_spent)
            if self.monthly_cap_usd > 0 and projected_monthly > self.monthly_cap_usd:
                raise SpendCapExceededError(self._demo_spent, self._monthly_spent)
            self._demo_spent = projected_demo
            self._monthly_spent = projected_monthly
        return estimate


class SpendCapExceededError(RuntimeError):
    """Signal that the configured spend budget has been exhausted."""

    def __init__(self, demo_spent: float, monthly_spent: float) -> None:
        """Retain current spend totals for diagnostics without pricing secrets."""
        super().__init__("spend_cap_exceeded")
        self.demo_spent = demo_spent
        self.monthly_spent = monthly_spent
