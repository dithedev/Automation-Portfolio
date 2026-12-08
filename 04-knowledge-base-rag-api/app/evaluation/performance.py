"""Run and aggregate the warm concurrency-1 cost and latency benchmark mix."""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from app.evaluation.cost import CostEstimate, PricingSnapshot, estimate_cost, mean_cost
from app.evaluation.usage import TokenUsage, summarize_latencies

AskFn = Callable[[str], Awaitable[tuple[TokenUsage, float, str]]]


@dataclass(frozen=True, slots=True)
class BenchmarkSample:
    """One measured request in the 60-request mix."""

    bucket: str
    question: str
    latency_ms: float
    cost_usd: float
    status: str
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True, slots=True)
class BenchmarkReport:
    """Aggregated cost/latency report with targets comparison."""

    as_of: str
    samples: tuple[BenchmarkSample, ...]
    overall_mean_cost: float
    simple_mean_cost: float
    complex_mean_cost: float
    session_mean_cost: float
    latency: dict[str, dict[str, float]]
    targets: dict[str, float]
    known_limitations: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize for machine-readable reports."""
        return {
            "as_of": self.as_of,
            "overall_mean_cost": self.overall_mean_cost,
            "simple_mean_cost": self.simple_mean_cost,
            "complex_mean_cost": self.complex_mean_cost,
            "session_mean_cost": self.session_mean_cost,
            "latency": self.latency,
            "targets": self.targets,
            "known_limitations": list(self.known_limitations),
            "samples": [asdict(sample) for sample in self.samples],
        }


def default_benchmark_questions_path() -> Path:
    """Return the packaged JSONL path for the benchmark question mix."""
    return Path(__file__).resolve().parents[2] / "eval" / "performance_questions.jsonl"


def load_benchmark_questions(path: Path | None = None) -> dict[str, list[str]]:
    """Load the 25/20/15 question mix from JSONL."""
    source = path or default_benchmark_questions_path()
    buckets: dict[str, list[str]] = {"simple": [], "complex": [], "session": []}
    for line in source.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        raw: dict[str, Any] = json.loads(line)
        bucket = str(raw.get("bucket") or "")
        question = str(raw.get("question") or "").strip()
        if bucket in buckets and question:
            buckets[bucket].append(question)
    return {
        "simple": buckets["simple"][:25],
        "complex": buckets["complex"][:20],
        "session": buckets["session"][:15],
    }


def default_benchmark_questions() -> dict[str, list[str]]:
    """Return the 25/20/15 question mix for warm c=1 benchmarking."""
    return load_benchmark_questions()


async def run_benchmark(
    ask: AskFn,
    *,
    pricing: PricingSnapshot,
    model_id: str,
    questions: dict[str, list[str]] | None = None,
) -> BenchmarkReport:
    """Execute the benchmark mix through a caller-provided ask function."""
    mix = questions or load_benchmark_questions()
    samples: list[BenchmarkSample] = []
    estimates: dict[str, list[CostEstimate]] = {
        "simple": [],
        "complex": [],
        "session": [],
    }
    for bucket, items in mix.items():
        for question in items:
            started = time.perf_counter()
            usage, _provider_latency, status = await ask(question)
            latency_ms = (time.perf_counter() - started) * 1000.0
            estimate = estimate_cost(usage, model_id=model_id, pricing=pricing)
            estimates[bucket].append(estimate)
            samples.append(
                BenchmarkSample(
                    bucket=bucket,
                    question=question,
                    latency_ms=latency_ms,
                    cost_usd=estimate.usd,
                    status=status,
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                )
            )
    all_estimates = [item for group in estimates.values() for item in group]
    latency = {
        bucket: summarize_latencies([s.latency_ms for s in samples if s.bucket == bucket])
        for bucket in ("simple", "complex", "session")
    }
    latency["overall"] = summarize_latencies([s.latency_ms for s in samples])
    targets = dict(pricing.targets)
    limitations: list[str] = []
    overall = mean_cost(all_estimates)
    simple = mean_cost(estimates["simple"])
    complex_mean = mean_cost(estimates["complex"])
    session_mean = mean_cost(estimates["session"])
    if simple > targets.get("simple_mean", 1e9):
        limitations.append(f"simple_mean_cost={simple:.6f}>{targets.get('simple_mean')}")
    if complex_mean > targets.get("complex_mean", 1e9):
        limitations.append(f"complex_mean_cost={complex_mean:.6f}>{targets.get('complex_mean')}")
    if session_mean > targets.get("summary_turn_mean", 1e9):
        limitations.append(
            f"session_mean_cost={session_mean:.6f}>{targets.get('summary_turn_mean')}"
        )
    if overall > targets.get("overall_mean", 1e9):
        limitations.append(f"overall_mean_cost={overall:.6f}>{targets.get('overall_mean')}")
    return BenchmarkReport(
        as_of=pricing.as_of,
        samples=tuple(samples),
        overall_mean_cost=overall,
        simple_mean_cost=simple,
        complex_mean_cost=complex_mean,
        session_mean_cost=session_mean,
        latency=latency,
        targets=targets,
        known_limitations=tuple(limitations),
    )


def write_report(path: Path, report: BenchmarkReport) -> None:
    """Write a machine-readable benchmark JSON report."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report.to_dict(), indent=2), encoding="utf-8")
