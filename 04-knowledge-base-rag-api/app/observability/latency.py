"""Request-local latency tracing for ask paths (measure-only; no public DTO fields)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from app.failures import FailureReason

ClockNs = Callable[[], int]


class StageName(StrEnum):
    """Named ask/conversation stages recorded in a LatencyTrace."""

    SESSION_GUARD = "session_guard"
    CONVERSATION_LOAD = "conversation_load"
    MEMORY_PACK = "memory_pack"
    SUMMARY = "summary"
    ANALYSIS = "analysis"
    RETRIEVAL = "retrieval"
    RECOVERY_TOTAL = "recovery_total"
    ASSESSMENT = "assessment"
    DIRECT_GROUNDED = "direct_grounded"
    ANSWER = "answer"
    STRUCTURED_VALIDATION = "structured_validation"
    REPAIR = "repair"
    VERIFICATION = "verification"
    COVERAGE_STATUS = "coverage_status"
    PERSISTENCE = "persistence"
    TOTAL_PIPELINE = "total_pipeline"
    CONVERSATION_TOTAL = "conversation_total"


class StageOutcome(StrEnum):
    """Outcome recorded for one stage timing."""

    SUCCESS = "success"
    SKIPPED = "skipped"
    FAILED = "failed"


class LatencyReasonCode(StrEnum):
    """Observability-only reason codes (not pipeline FailureReason values)."""

    RECORDER_FAILED = "recorder_failed"
    EARLY_EXIT = "early_exit"
    NOT_APPLICABLE = "not_applicable"
    REPLAYED = "replayed"
    VALIDATION_FAILED = "validation_failed"
    CANCELLED = "cancelled"


ReasonCode = FailureReason | LatencyReasonCode

PARENT_STAGES: frozenset[StageName] = frozenset(
    {
        StageName.TOTAL_PIPELINE,
        StageName.CONVERSATION_TOTAL,
        StageName.RECOVERY_TOTAL,
    }
)

PIPELINE_LEAF_STAGES: frozenset[StageName] = frozenset(
    {
        StageName.ANALYSIS,
        StageName.RETRIEVAL,
        StageName.ASSESSMENT,
        StageName.DIRECT_GROUNDED,
        StageName.ANSWER,
        StageName.STRUCTURED_VALIDATION,
        StageName.VERIFICATION,
        StageName.REPAIR,
        StageName.COVERAGE_STATUS,
    }
)

CONVERSATION_LEAF_STAGES: frozenset[StageName] = frozenset(
    {
        StageName.SESSION_GUARD,
        StageName.CONVERSATION_LOAD,
        StageName.MEMORY_PACK,
        StageName.SUMMARY,
        StageName.PERSISTENCE,
    }
)


@dataclass(frozen=True, slots=True)
class StageTiming:
    """One recorded stage interval (leaf or parent)."""

    stage: StageName
    duration_ms: int
    logical_llm_calls_delta: int
    outcome: StageOutcome
    reason_code: FailureReason | LatencyReasonCode | None
    occurrence: int


@dataclass(frozen=True, slots=True)
class LatencyTrace:
    """Frozen request-local timing snapshot."""

    stages: tuple[StageTiming, ...]
    pipeline_total_ms: int | None
    conversation_total_ms: int | None
    recorder_failed: bool = False

    def leaf_stages(self) -> tuple[StageTiming, ...]:
        """Return stages that enter the leaf sum (parents excluded)."""
        return tuple(stage for stage in self.stages if stage.stage not in PARENT_STAGES)

    def sum_recorded_stage_ms(self) -> int:
        """Sum leaf durations only."""
        return sum(stage.duration_ms for stage in self.leaf_stages())

    def pipeline_leaf_sum_ms(self) -> int:
        """Sum pipeline leaf durations including recovery children."""
        return sum(
            stage.duration_ms for stage in self.stages if stage.stage in PIPELINE_LEAF_STAGES
        )

    def recovery_child_sum_ms(self) -> int:
        """Sum recovery child leaves (retrieval/assessment occurrence >= 1)."""
        return sum(
            stage.duration_ms
            for stage in self.stages
            if stage.stage in {StageName.RETRIEVAL, StageName.ASSESSMENT} and stage.occurrence >= 1
        )

    def recovery_total_ms(self) -> int | None:
        """Return the recovery parent duration when recorded."""
        for stage in self.stages:
            if stage.stage is StageName.RECOVERY_TOTAL:
                return stage.duration_ms
        return None

    def unaccounted_ms(self, parent_ms: int | None, child_sum_ms: int) -> int | None:
        """Return nonnegative unaccounted ms; clamp tiny negative rounding to zero."""
        if parent_ms is None:
            return None
        diff = parent_ms - child_sum_ms
        if diff >= 0:
            return diff
        # Integer ms truncation of children can slightly exceed parent; treat as noise.
        if diff >= -len(self.stages):
            return 0
        return 0

    def recovery_unaccounted_ms(self) -> int | None:
        """recovery_total_ms minus recovery child leaves."""
        return self.unaccounted_ms(self.recovery_total_ms(), self.recovery_child_sum_ms())

    def pipeline_internal_unaccounted_ms(self) -> int | None:
        """total_pipeline_ms minus pipeline leaf durations."""
        return self.unaccounted_ms(self.pipeline_total_ms, self.pipeline_leaf_sum_ms())

    def to_telemetry_dict(self) -> dict[str, Any]:
        """Serialize machine-safe fields only (no prompts, answers, or secrets)."""
        return {
            "pipeline_total_ms": self.pipeline_total_ms,
            "conversation_total_ms": self.conversation_total_ms,
            "recorder_failed": self.recorder_failed,
            "sum_recorded_stage_ms": self.sum_recorded_stage_ms(),
            "pipeline_internal_unaccounted_ms": self.pipeline_internal_unaccounted_ms(),
            "recovery_unaccounted_ms": self.recovery_unaccounted_ms(),
            "stages": [
                {
                    "stage": stage.stage.value,
                    "duration_ms": stage.duration_ms,
                    "logical_llm_calls_delta": stage.logical_llm_calls_delta,
                    "outcome": stage.outcome.value,
                    "reason_code": (
                        stage.reason_code.value if stage.reason_code is not None else None
                    ),
                    "occurrence": stage.occurrence,
                }
                for stage in self.stages
            ],
        }


@dataclass(slots=True)
class _SpanState:
    """Mutable handle yielded by LatencyRecorder.span."""

    logical_llm_calls_delta: int = 0
    outcome: StageOutcome = StageOutcome.SUCCESS
    reason_code: FailureReason | LatencyReasonCode | None = None

    def set_llm_delta(self, value: int) -> None:
        """Record logical LLM calls attributed to this span."""
        self.logical_llm_calls_delta = max(0, value)

    def fail(self, reason: FailureReason | LatencyReasonCode) -> None:
        """Mark the span failed with a typed reason without raising."""
        self.outcome = StageOutcome.FAILED
        self.reason_code = reason


@dataclass(slots=True)
class LatencyRecorder:
    """Accumulate stage timings for one request; freeze once at the owner."""

    clock_ns: ClockNs = field(default=time.perf_counter_ns)
    _stages: list[StageTiming] = field(default_factory=list, init=False, repr=False)
    _frozen: LatencyTrace | None = field(default=None, init=False, repr=False)
    _recorder_failed: bool = field(default=False, init=False, repr=False)
    _open_parents: dict[StageName, int] = field(default_factory=dict, init=False, repr=False)

    def _now(self) -> int:
        """Return the current clock reading in nanoseconds."""
        return int(self.clock_ns())

    def _safe_append(self, timing: StageTiming) -> None:
        """Append a timing unless frozen; swallow recorder-internal errors."""
        if self._frozen is not None:
            return
        try:
            self._stages.append(timing)
        except Exception:
            self._recorder_failed = True

    def _mark_failed(self) -> None:
        """Mark the recorder as failed without raising to callers."""
        self._recorder_failed = True

    @contextmanager
    def span(
        self,
        stage: StageName,
        *,
        occurrence: int = 0,
    ) -> Iterator[_SpanState]:
        """Measure one stage. Recorder errors never escape to callers."""
        handle = _SpanState()
        if self._frozen is not None:
            yield handle
            return
        start_ns = 0
        try:
            start_ns = self._now()
        except Exception:
            self._mark_failed()
            yield handle
            return
        try:
            yield handle
        except BaseException as exc:
            # Include CancelledError/TimeoutError so wait_for cancel still records
            # the in-flight stage (Exception-only left open spans invisible).
            if handle.outcome is StageOutcome.SUCCESS:
                handle.outcome = StageOutcome.FAILED
                if handle.reason_code is None:
                    if isinstance(exc, (TimeoutError, asyncio.CancelledError)):
                        handle.reason_code = LatencyReasonCode.CANCELLED
                    else:
                        handle.reason_code = FailureReason.INTERNAL
            try:
                end_ns = self._now()
                duration_ms = max(0, (end_ns - start_ns) // 1_000_000)
                self._safe_append(
                    StageTiming(
                        stage=stage,
                        duration_ms=duration_ms,
                        logical_llm_calls_delta=handle.logical_llm_calls_delta,
                        outcome=handle.outcome,
                        reason_code=handle.reason_code,
                        occurrence=occurrence,
                    )
                )
            except Exception:
                self._mark_failed()
            raise
        try:
            end_ns = self._now()
            duration_ms = max(0, (end_ns - start_ns) // 1_000_000)
            self._safe_append(
                StageTiming(
                    stage=stage,
                    duration_ms=duration_ms,
                    logical_llm_calls_delta=handle.logical_llm_calls_delta,
                    outcome=handle.outcome,
                    reason_code=handle.reason_code,
                    occurrence=occurrence,
                )
            )
        except Exception:
            self._mark_failed()

    def record_skipped(
        self,
        stage: StageName,
        *,
        reason_code: LatencyReasonCode,
        occurrence: int = 0,
    ) -> None:
        """Record a planned stage that did not run."""
        self._safe_append(
            StageTiming(
                stage=stage,
                duration_ms=0,
                logical_llm_calls_delta=0,
                outcome=StageOutcome.SKIPPED,
                reason_code=reason_code,
                occurrence=occurrence,
            )
        )

    def record_failed(
        self,
        stage: StageName,
        *,
        reason_code: FailureReason | LatencyReasonCode,
        duration_ms: int = 0,
        occurrence: int = 0,
        logical_llm_calls_delta: int = 0,
    ) -> None:
        """Record a failed stage without a live span."""
        self._safe_append(
            StageTiming(
                stage=stage,
                duration_ms=max(0, duration_ms),
                logical_llm_calls_delta=max(0, logical_llm_calls_delta),
                outcome=StageOutcome.FAILED,
                reason_code=reason_code,
                occurrence=occurrence,
            )
        )

    def record_success(
        self,
        stage: StageName,
        *,
        duration_ms: int,
        occurrence: int = 0,
        logical_llm_calls_delta: int = 0,
    ) -> None:
        """Record a completed stage with an explicit duration."""
        self._safe_append(
            StageTiming(
                stage=stage,
                duration_ms=max(0, duration_ms),
                logical_llm_calls_delta=max(0, logical_llm_calls_delta),
                outcome=StageOutcome.SUCCESS,
                reason_code=None,
                occurrence=occurrence,
            )
        )

    def now_ns(self) -> int:
        """Return the recorder clock in nanoseconds."""
        return self._now()

    def has_stage(self, stage: StageName, *, occurrence: int | None = None) -> bool:
        """Return whether a stage (optionally occurrence) was already recorded."""
        for item in self._stages:
            if item.stage is stage and (occurrence is None or item.occurrence == occurrence):
                return True
        return False

    def skip_pipeline_leaves(
        self,
        *,
        reason_code: LatencyReasonCode,
        include_recovery_children: bool = True,
    ) -> None:
        """Mark remaining pipeline leaves skipped when not already recorded."""
        for stage in (
            StageName.ANALYSIS,
            StageName.RETRIEVAL,
            StageName.ASSESSMENT,
            StageName.DIRECT_GROUNDED,
            StageName.ANSWER,
            StageName.STRUCTURED_VALIDATION,
            StageName.VERIFICATION,
            StageName.REPAIR,
            StageName.COVERAGE_STATUS,
        ):
            if not self.has_stage(stage, occurrence=0):
                self.record_skipped(stage, reason_code=reason_code, occurrence=0)
        if include_recovery_children:
            if not self.has_stage(StageName.RETRIEVAL, occurrence=1):
                self.record_skipped(
                    StageName.RETRIEVAL,
                    reason_code=LatencyReasonCode.NOT_APPLICABLE,
                    occurrence=1,
                )
            if not self.has_stage(StageName.ASSESSMENT, occurrence=1):
                self.record_skipped(
                    StageName.ASSESSMENT,
                    reason_code=LatencyReasonCode.NOT_APPLICABLE,
                    occurrence=1,
                )
        if not self.has_stage(StageName.RECOVERY_TOTAL):
            self.record_skipped(
                StageName.RECOVERY_TOTAL,
                reason_code=LatencyReasonCode.NOT_APPLICABLE,
            )

    def skip_conversation_leaves_for_replay(self) -> None:
        """Mark non-guard conversation and pipeline leaves as replayed skips."""
        for stage in (
            StageName.CONVERSATION_LOAD,
            StageName.SUMMARY,
            StageName.MEMORY_PACK,
            StageName.PERSISTENCE,
        ):
            if not self.has_stage(stage):
                self.record_skipped(stage, reason_code=LatencyReasonCode.REPLAYED)
        self.skip_pipeline_leaves(reason_code=LatencyReasonCode.REPLAYED)

    def freeze(self) -> LatencyTrace:
        """Finalize once; later calls return the same immutable trace."""
        if self._frozen is not None:
            return self._frozen
        try:
            pipeline_total: int | None = None
            conversation_total: int | None = None
            for stage in self._stages:
                if stage.stage is StageName.TOTAL_PIPELINE:
                    pipeline_total = stage.duration_ms
                elif stage.stage is StageName.CONVERSATION_TOTAL:
                    conversation_total = stage.duration_ms
            if self._recorder_failed and not any(
                stage.reason_code is LatencyReasonCode.RECORDER_FAILED for stage in self._stages
            ):
                self._stages.append(
                    StageTiming(
                        stage=StageName.TOTAL_PIPELINE,
                        duration_ms=0,
                        logical_llm_calls_delta=0,
                        outcome=StageOutcome.FAILED,
                        reason_code=LatencyReasonCode.RECORDER_FAILED,
                        occurrence=0,
                    )
                )
            self._frozen = LatencyTrace(
                stages=tuple(self._stages),
                pipeline_total_ms=pipeline_total,
                conversation_total_ms=conversation_total,
                recorder_failed=self._recorder_failed,
            )
        except Exception:
            self._recorder_failed = True
            self._frozen = LatencyTrace(
                stages=(),
                pipeline_total_ms=None,
                conversation_total_ms=None,
                recorder_failed=True,
            )
        return self._frozen
