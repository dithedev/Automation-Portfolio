"""Unit gates for multi-stage sinks, parse metadata, and quality_trace privacy."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel

from app.config import Settings
from app.providers.llm import LlmCallStage, ParseCallMetadata
from app.providers.openai_llm import OpenAILlmProvider
from app.understanding.service import QueryAnalysisService
from tests.support.stub_llm import StubLlmProvider


class _TinySchema(BaseModel):
    """Minimal schema for provider parse tests."""

    value: str


class _RecordingResponses:
    """Fake responses.parse that records kwargs and returns completed payloads."""

    def __init__(self, *, served_tier: str | None = "priority") -> None:
        """Retain call kwargs and a served-tier echo."""
        self.calls: list[dict[str, Any]] = []
        self._served_tier = served_tier
        self._gate = asyncio.Event()
        self._release = asyncio.Event()
        self._entered = 0

    async def parse(self, **kwargs: Any) -> Any:
        """Record kwargs; optionally rendezvous for concurrency tests."""
        self.calls.append(dict(kwargs))
        self._entered += 1
        if self._entered >= 2:
            self._gate.set()
        await self._release.wait()
        usage = SimpleNamespace(
            input_tokens=11,
            output_tokens=7,
            output_tokens_details=SimpleNamespace(reasoning_tokens=0),
            input_tokens_details=SimpleNamespace(cached_tokens=0),
        )
        return SimpleNamespace(
            status="completed",
            output_parsed=_TinySchema(value=f"ok-{kwargs.get('service_tier')}"),
            usage=usage,
            service_tier=self._served_tier,
        )


def _provider_with_recording(
    *,
    served_tier: str | None = "priority",
) -> tuple[OpenAILlmProvider, _RecordingResponses]:
    """Build a provider whose HTTP client is replaced by a recording fake."""
    provider = OpenAILlmProvider(api_key="test-key", timeout_seconds=5)
    fake = _RecordingResponses(served_tier=served_tier)
    provider._client = SimpleNamespace(responses=fake)  # type: ignore[assignment]  # noqa: SLF001
    return provider, fake


def test_fast_pipeline_settings_removed() -> None:
    """Ask-pipeline Fast knobs must not remain in Settings or .env.example."""
    assert "ask_pipeline_service_tier" not in Settings.model_fields
    assert "analysis_service_tier" not in Settings.model_fields
    assert "assessment_gate_mode" not in Settings.model_fields
    example = Path(".env.example").read_text(encoding="utf-8")
    assert "ASK_PIPELINE_SERVICE_TIER" not in example
    assert "ANALYSIS_SERVICE_TIER" not in example
    assert "ASSESSMENT_GATE_MODE" not in example
    assert "legacy_multi_doc" not in example
    assert "signal_based" not in example


def test_fast_resolve_helpers_absent() -> None:
    """Fast stage mapping helpers must be removed from the LLM provider module."""
    import app.providers.llm as llm_mod

    assert not hasattr(llm_mod, "resolve_stage_service_tier")
    assert not hasattr(llm_mod, "map_ask_pipeline_service_tier")
    assert not hasattr(llm_mod, "is_fast_served_tier")
    assert not hasattr(llm_mod, "AskPipelineServiceTier")
    assert not hasattr(LlmCallStage, "summary")


@pytest.mark.asyncio
async def test_parse_omits_service_tier_when_none() -> None:
    """Default path must not send service_tier to the SDK."""
    provider, fake = _provider_with_recording()
    fake._release.set()
    result = await provider.parse(
        model="stub-model",
        prompt="q",
        schema=_TinySchema,
        reasoning_effort="none",
        max_output_tokens=32,
        service_tier=None,
    )
    assert result.value.startswith("ok-")
    assert "service_tier" not in fake.calls[0]


@pytest.mark.asyncio
async def test_parse_passes_optional_service_tier() -> None:
    """Optional SDK service_tier still forwards when an explicit value is set."""
    provider, fake = _provider_with_recording()
    fake._release.set()
    await provider.parse(
        model="stub-model",
        prompt="q",
        schema=_TinySchema,
        reasoning_effort="none",
        max_output_tokens=32,
        service_tier="default",
    )
    assert fake.calls[0]["service_tier"] == "default"


@pytest.mark.asyncio
async def test_provider_emits_llm_stage_none() -> None:
    """Provider metadata always leaves llm_stage unset."""
    captured: list[ParseCallMetadata] = []
    provider, fake = _provider_with_recording(served_tier="default")
    fake._release.set()
    await provider.parse(
        model="stub-model",
        prompt="q",
        schema=_TinySchema,
        reasoning_effort="none",
        max_output_tokens=32,
        service_tier="default",
        on_metadata=captured.append,
    )
    assert len(captured) == 1
    meta = captured[0]
    assert meta.llm_stage is None
    assert meta.requested_service_tier == "default"
    assert meta.served_service_tier == "default"
    assert meta.usage is not None
    assert meta.usage.input_tokens == 11
    assert not hasattr(provider, "last_service_tier")
    assert not hasattr(provider, "on_metadata")


@pytest.mark.asyncio
async def test_sink_for_stamps_stage_copy() -> None:
    """Ask-owned sink copies metadata with a concrete stage before storage."""
    from app.services.ask_pipeline import _sink_for

    collector: list[ParseCallMetadata] = []
    sink = _sink_for(LlmCallStage.answer, collector)
    original = ParseCallMetadata(
        requested_service_tier=None,
        served_service_tier="default",
        provider_attempts=1,
        usage=None,
        llm_stage=None,
    )
    sink(original)
    assert original.llm_stage is None
    assert len(collector) == 1
    assert collector[0].llm_stage is LlmCallStage.answer
    assert collector[0] is not original
    assert replace(original, llm_stage=LlmCallStage.answer) == collector[0]


@pytest.mark.asyncio
async def test_concurrent_parses_isolate_sinks() -> None:
    """Two concurrent parses must not leak metadata across sinks."""
    sink_a: list[ParseCallMetadata] = []
    sink_b: list[ParseCallMetadata] = []
    provider, fake = _provider_with_recording(served_tier="default")

    async def _run_a() -> _TinySchema:
        """Parse with an explicit default tier into sink_a."""
        return await provider.parse(
            model="stub-model",
            prompt="a",
            schema=_TinySchema,
            reasoning_effort="none",
            max_output_tokens=32,
            service_tier="default",
            on_metadata=sink_a.append,
        )

    async def _run_b() -> _TinySchema:
        """Parse with an omitted service tier into sink_b."""
        return await provider.parse(
            model="stub-model",
            prompt="b",
            schema=_TinySchema,
            reasoning_effort="none",
            max_output_tokens=32,
            service_tier=None,
            on_metadata=sink_b.append,
        )

    async def _release_when_both_entered() -> None:
        """Unblock both in-flight parses after both have entered."""
        await fake._gate.wait()
        fake._release.set()

    result_a, result_b, _ = await asyncio.gather(
        _run_a(),
        _run_b(),
        _release_when_both_entered(),
    )
    assert result_a.value == "ok-default"
    assert result_b.value.startswith("ok-")
    assert len(sink_a) == 1
    assert len(sink_b) == 1
    assert sink_a[0].requested_service_tier == "default"
    assert sink_b[0].requested_service_tier is None
    assert sink_a[0] is not sink_b[0]


@pytest.mark.asyncio
async def test_analysis_inherit_omits_tier() -> None:
    """Production default leaves service_tier unset on the provider call."""
    provider = StubLlmProvider()
    service = QueryAnalysisService(
        provider,
        model="gpt-6-luna",
        service_tier=None,
    )
    await service.analyze("What is the Team annual payment?")
    assert provider.service_tiers == [None]
    assert service.parse_metadata is not None
    assert service.parse_metadata.requested_service_tier is None


_SECRET_LEAK = "SECRET_TOKEN_sk-leak-do-not-surface"


def _raising_sink(_meta: ParseCallMetadata) -> None:
    """Observability sink that always fails with secret-like text."""
    raise RuntimeError(_SECRET_LEAK)


@pytest.mark.asyncio
async def test_parse_returns_model_when_metadata_sink_raises() -> None:
    """Successful parse still returns ModelT when on_metadata raises."""
    provider, fake = _provider_with_recording(served_tier="default")
    fake._release.set()
    result = await provider.parse(
        model="stub-model",
        prompt="user question about pricing",
        schema=_TinySchema,
        reasoning_effort="none",
        max_output_tokens=32,
        service_tier="default",
        on_metadata=_raising_sink,
    )
    assert isinstance(result, _TinySchema)
    assert result.value == "ok-default"


@pytest.mark.asyncio
async def test_metadata_sink_exception_does_not_leak_secret_text(
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Callback exception and secret-like text must not appear in logs/stdout."""
    provider, fake = _provider_with_recording(served_tier="default")
    fake._release.set()
    result = await provider.parse(
        model="stub-model",
        prompt="neutral question",
        schema=_TinySchema,
        reasoning_effort="none",
        max_output_tokens=32,
        service_tier="default",
        on_metadata=_raising_sink,
    )
    assert result.value == "ok-default"
    combined = capsys.readouterr().out + capsys.readouterr().err + caplog.text
    assert _SECRET_LEAK not in combined
    assert "SECRET_TOKEN" not in combined


@pytest.mark.asyncio
async def test_provider_failure_not_swallowed_by_metadata_failsafe() -> None:
    """Typed provider failures must still raise; fail-safe catches only the sink."""

    def _incomplete(_n: int) -> SimpleNamespace:
        """Build an incomplete response that must become StructuredFailure."""
        return SimpleNamespace(
            status="incomplete",
            output_parsed=None,
            usage=None,
            service_tier="default",
            incomplete_details=SimpleNamespace(reason="max_output_tokens"),
        )

    from app.failures import FailureReason, FailureStage, StructuredFailure

    provider = OpenAILlmProvider(api_key="test-key", timeout_seconds=5)
    fake = SimpleNamespace(parse=None)

    async def _parse(**kwargs: Any) -> Any:
        """Return an incomplete fake Responses payload."""
        del kwargs
        return _incomplete(1)

    fake.parse = _parse
    provider._client = SimpleNamespace(responses=fake)  # type: ignore[assignment]  # noqa: SLF001

    with pytest.raises(StructuredFailure) as caught:
        await provider.parse(
            model="stub-model",
            prompt="q",
            schema=_TinySchema,
            reasoning_effort="none",
            max_output_tokens=32,
            on_metadata=_raising_sink,
        )
    assert caught.value.info.stage is FailureStage.PROVIDER
    assert caught.value.info.reason is FailureReason.OUTPUT_INCOMPLETE


@pytest.mark.asyncio
async def test_ask_succeeds_when_analysis_metadata_sink_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ask remains successful when the analysis metadata sink raises."""
    from app.domain.enums import AnswerStatus
    from app.services import ask_pipeline
    from app.understanding.service import QueryAnalysisService as RealAnalyzer

    class _StubLlm(StubLlmProvider):
        """Closeable stub for ask finally."""

        async def close(self) -> None:
            """No-op close for ask finally."""
            return None

    original_init = RealAnalyzer.__init__

    def _init_with_raising_sink(
        self: RealAnalyzer,
        provider: StubLlmProvider,
        *,
        model: str,
        max_output_tokens: int = 700,
        service_tier: object | None = None,
        on_metadata: object | None = None,
    ) -> None:
        """Force a raising sink regardless of ask wiring."""
        del on_metadata
        original_init(
            self,
            provider,
            model=model,
            max_output_tokens=max_output_tokens,
            service_tier=service_tier,  # type: ignore[arg-type]
            on_metadata=_raising_sink,
        )

    monkeypatch.setattr(ask_pipeline, "_llm_provider", lambda settings: _StubLlm())
    monkeypatch.setattr(RealAnalyzer, "__init__", _init_with_raising_sink)
    monkeypatch.setattr(ask_pipeline, "QueryAnalysisService", RealAnalyzer)

    result = await ask_pipeline.ask(
        "Thanks",
        corpus_name="c",
        settings=_stub_settings_for_ask(),  # type: ignore[arg-type]
        database=object(),  # type: ignore[arg-type]
        index=object(),  # type: ignore[arg-type]
        embeddings=object(),  # type: ignore[arg-type]
    )
    assert result.answer.status is AnswerStatus.INTERACTION
    assert _SECRET_LEAK not in str(result.answer.trace_notes)
    assert _SECRET_LEAK not in str(result.answer.model_dump())
    if result.latency is not None:
        assert _SECRET_LEAK not in str(result.latency.to_telemetry_dict())
    assert all(meta.llm_stage is not None for meta in result.llm_call_metadata)


@pytest.mark.asyncio
async def test_ask_result_metadata_never_has_none_stage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AskResult.llm_call_metadata entries must always carry a concrete stage."""
    from app.domain.enums import AnswerStatus
    from app.services import ask_pipeline

    class _StubLlm(StubLlmProvider):
        """Closeable stub for ask finally."""

        async def close(self) -> None:
            """No-op close for ask finally."""
            return None

    monkeypatch.setattr(ask_pipeline, "_llm_provider", lambda settings: _StubLlm())
    result = await ask_pipeline.ask(
        "Thanks",
        corpus_name="c",
        settings=_stub_settings_for_ask(),  # type: ignore[arg-type]
        database=object(),  # type: ignore[arg-type]
        index=object(),  # type: ignore[arg-type]
        embeddings=object(),  # type: ignore[arg-type]
    )
    assert result.answer.status is AnswerStatus.INTERACTION
    assert result.llm_call_metadata
    assert all(meta.llm_stage is not None for meta in result.llm_call_metadata)
    assert all(meta.llm_stage is LlmCallStage.analysis for meta in result.llm_call_metadata)
    assert result.quality_trace is not None


def _stub_settings_for_ask() -> object:
    """Minimal settings for greeting early-exit ask."""
    return SimpleNamespace(
        active_openai_model="test-model",
        analysis_max_output_tokens=128,
        openai_api_key=SimpleNamespace(get_secret_value=lambda: "x"),
        openai_timeout_seconds=1.0,
        direct_grounded_route="off",
    )


def test_ask_response_public_fields_unchanged() -> None:
    """AskResponse must not gain latency, metadata, or quality_trace fields."""
    from app.api.schemas import AskResponse

    fields = set(AskResponse.model_fields)
    assert "latency" not in fields
    assert "analysis_parse_metadata" not in fields
    assert "llm_call_metadata" not in fields
    assert "quality_trace" not in fields
    assert "service_tier" not in fields
    assert "analysis_service_tier" not in fields
    assert "ask_pipeline_service_tier" not in fields
    assert "assessment_gate_mode" not in fields
    assert "error_stage" not in fields
    assert "error_reason" not in fields
    assert "failure_stage" not in fields
    assert "failure_reason_code" not in fields
    assert "traceback" not in fields


def test_quality_trace_not_in_mapping_dump() -> None:
    """map_ask_result must not expose quality_trace on AskResponse."""
    from uuid import uuid4

    from app.api.mapping import map_ask_result
    from app.domain.enums import AnswerStatus
    from app.services.answer_schemas import CoverageSummary, PublishedAnswer
    from app.services.ask_pipeline import AskResult, DraftClaimTrace, QualityTrace

    published = PublishedAnswer(
        status=AnswerStatus.INTERACTION,
        grounded=False,
        coverage=CoverageSummary(answered_parts=0, total_parts=0),
    )
    quality = QualityTrace(
        analysis_dump={"resolved_question": "secret-draft"},
        retrieval_hits=(),
        assessment_summary=None,
        draft_claims=(
            DraftClaimTrace(
                claim_id="c1",
                part_id="p1",
                text="draft claim text must stay internal",
                evidence_refs=("S1",),
            ),
        ),
        draft_validation_codes=("claim_ref_invalid",),
        verify_issue_codes=(),
        final_status="interaction",
        final_coverage={"answered_parts": 0, "total_parts": 0, "unanswered_part_ids": []},
        repaired=False,
    )
    result = AskResult(
        answer=published,
        analysis=None,
        retrieval=None,
        assessment=None,
        quality_trace=quality,
    )
    response = map_ask_result(result, request_id=str(uuid4()))
    dumped = response.model_dump(mode="json")
    blob = str(dumped)
    assert "quality_trace" not in dumped
    assert "draft claim text must stay internal" not in blob
    assert "secret-draft" not in blob
    assert "claim_ref_invalid" not in blob


def test_session_ask_outcome_persistence_payload_free_of_quality_trace() -> None:
    """AskResponse.model_dump used for idempotency must not include quality_trace."""
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    from app.api.schemas import AskResponse
    from app.domain.enums import AnswerStatus
    from app.domain.models import Session
    from app.services.ask_pipeline import QualityTrace
    from app.services.conversations import SessionAskOutcome

    response = AskResponse(
        request_id=str(uuid4()),
        status=AnswerStatus.INTERACTION.value,
        answer="hi",
        grounded=False,
        coverage="none",
    )
    quality = QualityTrace(
        analysis_dump={"x": 1},
        retrieval_hits=(),
        assessment_summary=None,
        draft_claims=(),
        draft_validation_codes=("x",),
        verify_issue_codes=(),
        final_status="interaction",
        final_coverage=None,
        repaired=False,
    )
    now = datetime.now(UTC)
    session = Session(
        id=uuid4(),
        client_id="c",
        revision=0,
        created_at=now,
        last_activity_at=now,
        idle_expires_at=now + timedelta(hours=1),
        absolute_expires_at=now + timedelta(days=1),
    )
    outcome = SessionAskOutcome(
        response=response,
        replayed=False,
        session=session,
        quality_trace=quality,
    )
    # Persistence path uses AskResponse.model_dump only - quality_trace stays parallel.
    persisted = outcome.response.model_dump(mode="json")
    assert "quality_trace" not in persisted
    assert "draft_claims" not in str(persisted)
    assert outcome.quality_trace is quality
