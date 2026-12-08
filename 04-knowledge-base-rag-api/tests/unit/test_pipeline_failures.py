"""Typed failure taxonomy and soft-ERROR publication regressions."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.errors import register_exception_handlers
from app.api.mapping import map_ask_result
from app.domain.enums import AnswerStatus
from app.failures import (
    FailureReason,
    FailureStage,
    StructuredFailure,
    map_legacy_index_validation_message,
    recontextualize_failure,
    structured_failure,
)
from app.indexing.errors import IndexUnavailable, IndexValidationError
from app.services.answer_schemas import CoverageSummary, PublishedAnswer
from app.services.ask_pipeline import AskResult, _coerce_structured_failure, _soft_error_answer
from app.texts.answering import ASSESSMENT_ALLOWLIST_INVALID
from app.texts.api import ERROR_INDEX_UNAVAILABLE
from app.texts.understanding import ANALYSIS_PROVIDER_FAILED
from app.understanding.service import QueryAnalysisService


def test_structured_failure_does_not_subclass_index_validation_error() -> None:
    """StructuredFailure must stay independent of IndexValidationError."""
    failure = structured_failure(
        stage=FailureStage.PROVIDER,
        reason=FailureReason.SCHEMA_FAILURE,
        retryable=False,
    )
    assert isinstance(failure, StructuredFailure)
    assert not isinstance(failure, IndexValidationError)


def test_recontextualize_preserves_reason_and_attempts() -> None:
    """Service boundary recontextualizes stage only."""
    original = structured_failure(
        stage=FailureStage.PROVIDER,
        reason=FailureReason.OUTPUT_INCOMPLETE,
        retryable=False,
        provider_attempts=1,
    )
    moved = recontextualize_failure(original, FailureStage.ANALYSIS)
    assert moved.info.stage is FailureStage.ANALYSIS
    assert moved.info.reason is FailureReason.OUTPUT_INCOMPLETE
    assert moved.info.retryable is False
    assert moved.info.provider_attempts == 1
    assert moved.info.provider_retries == 0
    assert moved.info.logical_call_id is None


def test_legacy_mapper_uses_exact_constant_equality() -> None:
    """Transitional mapper maps known messages only by exact constant equality."""
    from app.understanding.codes import AnalysisStructureCode

    allow = map_legacy_index_validation_message(
        ASSESSMENT_ALLOWLIST_INVALID,
        stage=FailureStage.ASSESSMENT,
    )
    assert allow.info.reason is FailureReason.ALLOWLIST_INVALID
    assert allow.info.retryable is False
    structure = map_legacy_index_validation_message(
        AnalysisStructureCode.REQUESTED_RESULT_MISSING.value,
        stage=FailureStage.ANALYSIS,
    )
    assert structure.info.reason is FailureReason.DOMAIN_INVARIANT
    assert structure.info.retryable is False
    for code in AnalysisStructureCode:
        mapped = map_legacy_index_validation_message(code.value, stage=FailureStage.ANALYSIS)
        assert mapped.info.reason is FailureReason.DOMAIN_INVARIANT
    unknown = map_legacy_index_validation_message(
        "some unexpected free-form message",
        stage=FailureStage.ANALYSIS,
    )
    assert unknown.info.reason is FailureReason.INTERNAL
    assert unknown.info.retryable is False


def test_soft_error_keeps_legacy_note_and_safe_fields() -> None:
    """Soft ERROR publication keeps opaque legacy notes and typed fields."""
    failure = structured_failure(
        stage=FailureStage.ASSESSMENT,
        reason=FailureReason.ALLOWLIST_INVALID,
        retryable=False,
        provider_attempts=None,
    )
    published = _soft_error_answer(
        failure=failure,
        legacy_note="assessment_error",
        llm_calls=1,
        embedding_calls=0,
        unanswered_parts=("p1",),
        total_parts=1,
    )
    assert published.status is AnswerStatus.ERROR
    assert "assessment_error" in published.trace_notes
    assert "failure:allowlist_invalid" in published.trace_notes
    assert published.failure_stage == "assessment"
    assert published.failure_reason_code == "allowlist_invalid"
    assert published.failure_retryable is False
    assert published.provider_attempts is None
    assert published.provider_retries is None
    blob = " ".join(published.trace_notes)
    assert "Traceback" not in blob
    assert ASSESSMENT_ALLOWLIST_INVALID not in blob or "allowlist_invalid" in blob


def test_soft_error_propagates_provider_retries_from_attempts() -> None:
    """Soft ERROR carries provider_attempts and derived provider_retries safely."""
    failure = structured_failure(
        stage=FailureStage.PROVIDER,
        reason=FailureReason.OUTPUT_INCOMPLETE,
        retryable=False,
        provider_attempts=1,
    )
    published = _soft_error_answer(
        failure=failure,
        legacy_note="analysis_error",
        llm_calls=1,
        embedding_calls=0,
    )
    assert published.provider_attempts == 1
    assert published.provider_retries == 0
    assert published.failure_retryable is False
    assert "max_output_tokens" not in " ".join(published.trace_notes)
    assert "prompt" not in " ".join(published.trace_notes).lower()


def test_soft_error_preserves_analysis_attempt_notes(capsys: pytest.CaptureFixture[str]) -> None:
    """Analysis soft-ERROR keeps attempt notes on the answer and ask_soft_error log."""
    import json
    import logging

    from app.constants import EVENT_ASK_SOFT_ERROR

    logging.getLogger("rag.structured").handlers.clear()
    failure = structured_failure(
        stage=FailureStage.ANALYSIS,
        reason=FailureReason.SCHEMA_FAILURE,
        retryable=False,
        provider_attempts=1,
    )
    published = _soft_error_answer(
        failure=failure,
        legacy_note="analysis_provider_error",
        llm_calls=2,
        embedding_calls=0,
        prior_notes=(
            "analysis_attempts:2",
            "analysis_contract_retry:schema_failure",
        ),
        analysis_attempts=2,
    )
    assert "analysis_attempts:2" in published.trace_notes
    assert "analysis_contract_retry:schema_failure" in published.trace_notes
    assert published.llm_calls == 2
    captured = capsys.readouterr().out
    lines = [line for line in captured.splitlines() if line.strip().startswith("{")]
    soft = [json.loads(line) for line in lines if EVENT_ASK_SOFT_ERROR in line]
    assert soft
    payload = soft[-1]
    assert payload.get("analysis_attempts") == 2
    assert payload.get("llm_calls") == 2
    assert payload.get("analysis_contract_retry") == "schema_failure"


def test_soft_error_verifier_exposes_stage_reason(capsys: pytest.CaptureFixture[str]) -> None:
    """Verifier soft-ERROR logs stage-stable reason without content payloads."""
    import json
    import logging

    from app.constants import EVENT_ASK_SOFT_ERROR

    logging.getLogger("rag.structured").handlers.clear()
    failure = structured_failure(
        stage=FailureStage.VERIFIER,
        reason=FailureReason.SCHEMA_FAILURE,
        retryable=False,
        provider_attempts=1,
    )
    published = _soft_error_answer(
        failure=failure,
        legacy_note="verifier_error",
        llm_calls=3,
        embedding_calls=1,
        prior_notes=("direct_grounded",),
    )
    assert "verifier_error" in published.trace_notes
    assert published.llm_calls == 3
    captured = capsys.readouterr().out
    lines = [line for line in captured.splitlines() if line.strip().startswith("{")]
    soft = [json.loads(line) for line in lines if EVENT_ASK_SOFT_ERROR in line]
    assert soft
    payload = soft[-1]
    assert payload.get("failure_stage") == "verifier"
    assert payload.get("verifier_failure_reason") == "schema_failure"
    assert payload.get("llm_calls") == 3


def test_repair_path_coerce_does_not_use_exception_text_for_branching() -> None:
    """Coercion reads typed info / exact legacy constants, not free-form substrings."""
    typed = structured_failure(
        stage=FailureStage.REPAIR,
        reason=FailureReason.SCHEMA_FAILURE,
        retryable=False,
    )
    coerced = _coerce_structured_failure(typed, stage=FailureStage.REPAIR)
    assert coerced.info.reason is FailureReason.SCHEMA_FAILURE
    legacy = IndexValidationError(ANALYSIS_PROVIDER_FAILED)
    mapped = _coerce_structured_failure(legacy, stage=FailureStage.ANALYSIS)
    assert mapped.info.reason is FailureReason.PROVIDER_FAILED


def test_map_ask_result_hides_raw_failure_details() -> None:
    """Public AskResponse stays TECHNICAL_ERROR without raw exception text."""
    published = PublishedAnswer(
        status=AnswerStatus.ERROR,
        grounded=False,
        claims=(),
        unanswered_parts=(),
        clarification_question=None,
        coverage=CoverageSummary(answered_parts=0, total_parts=0),
        trace_notes=("analysis_provider_error", "failure:schema_failure"),
        failure_stage="analysis",
        failure_reason_code="schema_failure",
        failure_retryable=False,
        provider_attempts=1,
    )
    response = map_ask_result(
        AskResult(answer=published, analysis=None, retrieval=None, assessment=None),
        request_id="req-1",
    )
    assert response.status == AnswerStatus.ERROR.value or response.status == "error"
    assert response.reason_code == "TECHNICAL_ERROR"
    payload = response.model_dump()
    assert "error_stage" not in payload
    assert "error_reason" not in payload
    assert "schema_failure" not in str(payload)
    assert "ValidationError" not in str(payload)
    assert "traceback" not in str(payload).lower()


@pytest.mark.asyncio
async def test_index_unavailable_remains_http_503() -> None:
    """IndexUnavailable must not become soft ERROR / HTTP 200."""
    application = FastAPI()
    register_exception_handlers(application)

    @application.get("/transport")
    async def _transport() -> None:
        """Raise typed index transport outage."""
        raise IndexUnavailable("connection refused")

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/transport")
    assert response.status_code == 503
    body = response.json()
    assert body["error"]["code"] == "INDEX_UNAVAILABLE"
    assert body["error"]["message"] == ERROR_INDEX_UNAVAILABLE
    assert body["error"]["retryable"] is True


@pytest.mark.asyncio
async def test_analysis_schema_failure_becomes_soft_error() -> None:
    """SCHEMA_FAILURE after one typed retry remains an analysis soft ERROR."""

    class _SchemaFailProvider:
        """Raise a provider-stage schema failure on every parse."""

        def __init__(self) -> None:
            """Track how many physical parse attempts occurred."""
            self.calls = 0

        async def parse(self, **kwargs):  # type: ignore[no-untyped-def]
            """Always fail with typed schema failure."""
            del kwargs
            self.calls += 1
            raise structured_failure(
                stage=FailureStage.PROVIDER,
                reason=FailureReason.SCHEMA_FAILURE,
                retryable=False,
                provider_attempts=1,
            )

        async def close(self) -> None:
            """Release no resources for this stub provider."""

    provider = _SchemaFailProvider()
    service = QueryAnalysisService(provider, model="stub", max_output_tokens=32)
    with pytest.raises(StructuredFailure) as caught:
        await service.analyze("What is the blue widget capacity?")
    assert caught.value.info.stage is FailureStage.ANALYSIS
    assert caught.value.info.reason is FailureReason.SCHEMA_FAILURE
    assert caught.value.info.retryable is False
    assert provider.calls == 2
    assert service.analysis_attempts == 2
    assert service.analysis_retry_code == FailureReason.SCHEMA_FAILURE.value
