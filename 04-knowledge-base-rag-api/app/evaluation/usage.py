"""Capture provider token usage and compute latency percentiles."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class TokenUsage:
    """Retain one provider call's reported token counts."""

    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cached_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        """Sum billed-ish tokens excluding double-counting cached if already in input."""
        return (
            max(0, self.input_tokens) + max(0, self.output_tokens) + max(0, self.reasoning_tokens)
        )

    def add(self, other: TokenUsage) -> TokenUsage:
        """Return a new usage that sums both events."""
        return TokenUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            reasoning_tokens=self.reasoning_tokens + other.reasoning_tokens,
            cached_tokens=self.cached_tokens + other.cached_tokens,
        )


@dataclass(slots=True)
class UsageAccumulator:
    """Collect usage events across logical LLM calls in one request."""

    events: list[TokenUsage] = field(default_factory=list)

    def record(self, usage: TokenUsage | None) -> None:
        """Append a non-empty usage event."""
        if usage is None:
            return
        self.events.append(usage)

    def total(self) -> TokenUsage:
        """Aggregate every recorded event."""
        total = TokenUsage()
        for event in self.events:
            total = total.add(event)
        return total

    @property
    def logical_calls(self) -> int:
        """Count recorded provider calls."""
        return len(self.events)


def percentile(values: list[float], pct: float) -> float:
    """Compute a nearest-rank percentile for a non-empty sample (pct in 0..100)."""
    if not values:
        return 0.0
    if pct <= 0:
        return float(min(values))
    if pct >= 100:
        return float(max(values))
    ordered = sorted(values)
    rank = (len(ordered) - 1) * (pct / 100.0)
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    weight = rank - low
    return float(ordered[low] * (1.0 - weight) + ordered[high] * weight)


def summarize_latencies(values_ms: list[float]) -> dict[str, float]:
    """Return p50/p95/max latency milliseconds."""
    if not values_ms:
        return {"p50_ms": 0.0, "p95_ms": 0.0, "max_ms": 0.0, "count": 0.0}
    return {
        "p50_ms": percentile(values_ms, 50),
        "p95_ms": percentile(values_ms, 95),
        "max_ms": float(max(values_ms)),
        "count": float(len(values_ms)),
    }
