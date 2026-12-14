"""Bounded OUTPUT_INCOMPLETE(max_output_tokens) budget recovery - free adversarial."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from app.constants import (
    ANALYSIS_MAX_OUTPUT_TOKENS,
    INCOMPLETE_REASON_MAX_OUTPUT_TOKENS,
    STRUCTURED_RETRY_TOKEN_CAP,
    VERIFIER_MAX_OUTPUT_TOKENS,
)
from app.domain.enums import AnswerStatus
from app.failures import (
    STRUCTURED_TRANSIENT_RETRY_REASONS,
    FailureReason,
    FailureStage,
    StructuredFailure,
    structured_failure,
)
from app.providers.structured_budget import (
    is_max_output_tokens_incomplete,
    retry_token_budget,
)
from app.services.answer_schemas import AnswerClaim, StructuredAnswer, VerifierResult
from app.services.ask_pipeline import _soft_error_answer
from app.services.evidence_schemas import EvidenceLabel, EvidenceSupport
from app.services.verification import VerificationService
from app.understanding.schemas import (
    PartAnswerMode,
    QueryAnalysis,
    QueryPart,
    SearchQuery,
    SourceMode,
)
from app.understanding.service import QueryAnalysisService, _retry_token_budget


def test_retry_token_budget_caps_and_floors() -> None:
    """Budget bump doubles (or +700) and respects the shared cap."""
    assert ANALYSIS_MAX_OUTPUT_TOKENS == 1400
    assert VERIFIER_MAX_OUTPUT_TOKENS == 1400
    assert retry_token_budget(700) == 1400
    assert retry_token_budget(1400) == STRUCTURED_RETRY_TOKEN_CAP
    assert _retry_token_budget(1400) == STRUCTURED_RETRY_TOKEN_CAP
    assert retry_token_budget(2000) == STRUCTURED_RETRY_TOKEN_CAP


def test_transport_transient_allowlist_excludes_max_output_tokens() -> None:
    """Transport retries must not expand incomplete budgets."""
    assert STRUCTURED_TRANSIENT_RETRY_REASONS == frozenset()
    assert INCOMPLETE_REASON_MAX_OUTPUT_TOKENS not in STRUCTURED_TRANSIENT_RETRY_REASONS


def test_is_max_output_tokens_incomplete_strict() -> None:
    """Only OUTPUT_INCOMPLETE + incomplete_reason=max_output_tokens qualifies."""
    ok = structured_failure(
        stage=FailureStage.PROVIDER,
        reason=FailureReason.OUTPUT_INCOMPLETE,
        retryable=False,
        incomplete_reason=INCOMPLETE_REASON_MAX_OUTPUT_TOKENS,
    )
    assert is_max_output_tokens_incomplete(ok) is True
    filtered = structured_failure(
        stage=FailureStage.PROVIDER,
        reason=FailureReason.OUTPUT_INCOMPLETE,
        retryable=False,
        incomplete_reason="content_filter",
    )
    assert is_max_output_tokens_incomplete(filtered) is False
    schema = structured_failure(
        stage=FailureStage.PROVIDER,
        reason=FailureReason.SCHEMA_FAILURE,
        retryable=False,
    )
    assert is_max_output_tokens_incomplete(schema) is False


def test_soft_error_logs_incomplete_reason(capsys: pytest.CaptureFixture[str]) -> None:
    """Soft-ERROR observability retains typed incomplete_reason without prompts."""
    import json
    import logging

    from app.constants import EVENT_ASK_SOFT_ERROR

    logging.getLogger("rag.structured").handlers.clear()
    failure = structured_failure(
        stage=FailureStage.VERIFIER,
        reason=FailureReason.OUTPUT_INCOMPLETE,
        retryable=False,
        provider_attempts=1,
        incomplete_reason=INCOMPLETE_REASON_MAX_OUTPUT_TOKENS,
    )
    published = _soft_error_answer(
        failure=failure,
        legacy_note="verifier_error",
        llm_calls=2,
        embedding_calls=0,
        prior_notes=("verifier_budget_recovery:max_output_tokens", "verifier_attempts:2"),
    )
    assert published.failure_reason_code == "output_incomplete"
    captured = capsys.readouterr().out
    soft = [
        json.loads(line)
        for line in captured.splitlines()
        if line.strip().startswith("{") and EVENT_ASK_SOFT_ERROR in line
    ]
    assert soft
    payload = soft[-1]
    assert payload.get("incomplete_reason") == INCOMPLETE_REASON_MAX_OUTPUT_TOKENS
    assert payload.get("verifier_budget_recovery") == "max_output_tokens"
    assert "prompt" not in str(payload).lower()


def _valid_lookup_analysis(question: str) -> QueryAnalysis:
    """Minimal knowledge lookup analysis."""
    return QueryAnalysis(
        resolved_question=question,
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        parts=(
            QueryPart(
                part_id="p1",
                text=question,
                answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                search_queries=(SearchQuery(text=question, language="en", role="english"),),
            ),
        ),
    )


class _ScriptedProvider:
    """Sequential parse outcomes with recorded max_output_tokens."""

    def __init__(self, outcomes: list[Any]) -> None:
        """Queue scripted parse outcomes for sequential consumption."""
        self.outcomes = list(outcomes)
        self.calls = 0
        self.max_output_tokens: list[int] = []

    async def parse(self, **kwargs: Any) -> Any:
        """Return or raise the next queued outcome; record token budget."""
        self.calls += 1
        self.max_output_tokens.append(int(kwargs["max_output_tokens"]))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def close(self) -> None:
        """No-op close for the scripted provider stub."""
        return None


@pytest.mark.asyncio
async def test_analysis_recovers_once_on_max_output_incomplete() -> None:
    """Analysis A1 recovers OUTPUT_INCOMPLETE(max_output_tokens) within 2 parses."""
    question = "What is the CatalogItem period total?"
    incomplete = structured_failure(
        stage=FailureStage.PROVIDER,
        reason=FailureReason.OUTPUT_INCOMPLETE,
        retryable=False,
        provider_attempts=1,
        incomplete_reason=INCOMPLETE_REASON_MAX_OUTPUT_TOKENS,
    )
    provider = _ScriptedProvider([incomplete, _valid_lookup_analysis(question)])
    service = QueryAnalysisService(provider, model="stub", max_output_tokens=700)
    analysis, _budget = await service.analyze(question)
    assert analysis.source_mode is SourceMode.KNOWLEDGE
    assert provider.calls == 2
    assert service.analysis_attempts == 2
    assert service.analysis_retry_code == FailureReason.OUTPUT_INCOMPLETE.value
    assert provider.max_output_tokens == [700, _retry_token_budget(700)]


@pytest.mark.asyncio
async def test_analysis_content_filter_incomplete_does_not_budget_retry() -> None:
    """content_filter incompleteness is not a budget-recovery contract code."""
    incomplete = structured_failure(
        stage=FailureStage.PROVIDER,
        reason=FailureReason.OUTPUT_INCOMPLETE,
        retryable=False,
        provider_attempts=1,
        incomplete_reason="content_filter",
    )
    provider = _ScriptedProvider([incomplete])
    service = QueryAnalysisService(provider, model="stub", max_output_tokens=700)
    with pytest.raises(StructuredFailure) as caught:
        await service.analyze("What is the blue widget capacity?")
    assert isinstance(caught.value, type(incomplete))
    assert provider.calls == 1
    assert service.analysis_attempts == 1


@pytest.mark.asyncio
async def test_analysis_second_max_output_incomplete_stays_raised() -> None:
    """Second OUTPUT_INCOMPLETE(max_output_tokens) remains fail-closed."""
    incomplete = structured_failure(
        stage=FailureStage.PROVIDER,
        reason=FailureReason.OUTPUT_INCOMPLETE,
        retryable=False,
        provider_attempts=1,
        incomplete_reason=INCOMPLETE_REASON_MAX_OUTPUT_TOKENS,
    )
    provider = _ScriptedProvider([incomplete, incomplete])
    service = QueryAnalysisService(provider, model="stub", max_output_tokens=700)
    with pytest.raises(StructuredFailure):
        await service.analyze("What is the blue widget capacity?")
    assert provider.calls == 2
    assert service.analysis_attempts == 2


def _label() -> EvidenceLabel:
    """One S-label for verifier fixtures."""
    return EvidenceLabel(
        label="S1",
        chunk_id=uuid4(),
        generation_id=uuid4(),
        document_id="doc-a",
        document_version="1.0",
        section_anchor="sec",
        start_offset=0,
        end_offset=12,
        content_hash="a" * 64,
        excerpt="Widget list amount is 55 units.",
        url="/v1/sources/doc-a",
        support=EvidenceSupport.SUPPORTS,
    )


@pytest.mark.asyncio
async def test_verifier_recovers_once_on_max_output_incomplete() -> None:
    """Verifier performs one budget recovery then succeeds; never skips the gate."""
    incomplete = structured_failure(
        stage=FailureStage.PROVIDER,
        reason=FailureReason.OUTPUT_INCOMPLETE,
        retryable=False,
        provider_attempts=1,
        incomplete_reason=INCOMPLETE_REASON_MAX_OUTPUT_TOKENS,
    )
    provider = _ScriptedProvider([incomplete, VerifierResult(issues=())])
    service = VerificationService(provider, model="stub", verifier_max_output_tokens=700)
    analysis = _valid_lookup_analysis("What is the widget amount?")
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Widget list amount is 55 units.",
                evidence_refs=("S1",),
                claim_type="numeric",
            ),
        ),
    )
    result = await service.verify(analysis, answer, (_label(),))
    assert result is not None
    assert result.issues == ()
    assert provider.calls == 2
    assert service.verifier_attempts == 2
    assert service.verifier_budget_recovery is True
    assert provider.max_output_tokens == [700, retry_token_budget(700)]


@pytest.mark.asyncio
async def test_verifier_second_incomplete_stays_fail_closed() -> None:
    """Verifier does not publish-skip: second incomplete re-raises."""
    incomplete = structured_failure(
        stage=FailureStage.PROVIDER,
        reason=FailureReason.OUTPUT_INCOMPLETE,
        retryable=False,
        provider_attempts=1,
        incomplete_reason=INCOMPLETE_REASON_MAX_OUTPUT_TOKENS,
    )
    provider = _ScriptedProvider([incomplete, incomplete])
    service = VerificationService(provider, model="stub", verifier_max_output_tokens=700)
    analysis = _valid_lookup_analysis("What is the widget amount?")
    answer = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Widget list amount is 55 units.",
                evidence_refs=("S1",),
            ),
        ),
    )
    with pytest.raises(StructuredFailure) as caught:
        await service.verify(analysis, answer, (_label(),))
    assert caught.value.info.reason is FailureReason.OUTPUT_INCOMPLETE
    assert caught.value.info.stage is FailureStage.VERIFIER
    assert provider.calls == 2
    assert service.verifier_budget_recovery is True


def _empty_assessment() -> Any:
    """Build a one-part SUPPORTS assessment for budget-recovery tests."""
    from app.services.evidence_schemas import EvidenceAssessment, PartAssessment

    return EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.SUPPORTS,
                selected_evidence_ids=("S1",),
            ),
        )
    )


@pytest.mark.asyncio
async def test_answer_recovers_once_on_max_output_incomplete() -> None:
    """AnsweringService recovers OUTPUT_INCOMPLETE(max_output_tokens) within 2 parses."""
    from app.services.answering import AnsweringService

    incomplete = structured_failure(
        stage=FailureStage.PROVIDER,
        reason=FailureReason.OUTPUT_INCOMPLETE,
        retryable=False,
        provider_attempts=1,
        incomplete_reason=INCOMPLETE_REASON_MAX_OUTPUT_TOKENS,
    )
    ok = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Widget list amount is 55 units.",
                evidence_refs=("S1",),
                claim_type="numeric",
            ),
        ),
    )
    provider = _ScriptedProvider([incomplete, ok])
    service = AnsweringService(provider, model="stub", max_output_tokens=700)
    analysis = _valid_lookup_analysis("What is the widget amount?")
    result = await service.generate(
        analysis,
        labels=(_label(),),
        assessment=_empty_assessment(),
    )
    assert result.claims
    assert provider.calls == 2
    assert service.answer_attempts == 2
    assert service.answer_budget_recovery is True
    assert provider.max_output_tokens == [700, retry_token_budget(700)]


@pytest.mark.asyncio
async def test_answer_recovers_once_on_schema_failure() -> None:
    """AnsweringService recovers SCHEMA_FAILURE once then succeeds."""
    from app.services.answering import AnsweringService

    schema = structured_failure(
        stage=FailureStage.PROVIDER,
        reason=FailureReason.SCHEMA_FAILURE,
        retryable=False,
        provider_attempts=1,
    )
    ok = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="Widget list amount is 55 units.",
                evidence_refs=("S1",),
                claim_type="numeric",
            ),
        ),
    )
    provider = _ScriptedProvider([schema, ok])
    service = AnsweringService(provider, model="stub", max_output_tokens=700)
    analysis = _valid_lookup_analysis("What is the widget amount?")
    result = await service.generate(
        analysis,
        labels=(_label(),),
        assessment=_empty_assessment(),
    )
    assert result.claims
    assert provider.calls == 2
    assert service.answer_schema_recovery is True
    assert provider.max_output_tokens == [700, retry_token_budget(700)]
