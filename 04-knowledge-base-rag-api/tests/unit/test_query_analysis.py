"""Verify query-analysis schema, effort routing, and protected-value checks."""

from __future__ import annotations

from typing import Any, cast

import pytest

from app.failures import FailureReason, FailureStage, StructuredFailure, structured_failure
from app.indexing.errors import IndexValidationError
from app.providers.llm import LlmProvider
from app.understanding.codes import AnalysisStructureCode
from app.understanding.risk_router import TurnSignals, select_analysis_effort
from app.understanding.schemas import (
    ConstraintKind,
    ConstraintMention,
    ConstraintUsageRole,
    PartAnswerMode,
    QueryAnalysis,
    QueryPart,
    SearchQuery,
    SourceMode,
)
from app.understanding.service import QueryAnalysisService, _retry_token_budget
from app.understanding.validation import validate_analysis_output
from tests.support.stub_llm import StubLlmProvider


def _analysis(**updates: object) -> QueryAnalysis:
    """Build one minimal valid analysis object."""
    base = QueryAnalysis(
        resolved_question="What is the Team annual payment of USD 240?",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        parts=(
            QueryPart(
                part_id="p1",
                text="What is the Team annual payment of USD 240?",
                answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                search_queries=(
                    SearchQuery(
                        text="What is the Team annual payment of USD 240?",
                        language="en",
                        role="english",
                    ),
                ),
            ),
        ),
        constraints=(
            ConstraintMention(
                constraint_id="c_num",
                kind=ConstraintKind.ASSERTION,
                usage_role=ConstraintUsageRole.FILTER,
                text="240",
                provenance="user_question",
            ),
        ),
    )
    return base.model_copy(update=updates) if updates else base


def test_simple_signals_use_none_effort() -> None:
    """Keep cheap analysis on short single-turn questions."""
    assert (
        select_analysis_effort(TurnSignals(question_chars=40, message_count=1, is_follow_up=False))
        == "none"
    )


def test_follow_up_and_long_questions_raise_to_low() -> None:
    """Raise effort only for documented structural signals."""
    assert (
        select_analysis_effort(TurnSignals(question_chars=40, message_count=2, is_follow_up=True))
        == "low"
    )
    assert (
        select_analysis_effort(TurnSignals(question_chars=300, message_count=1, is_follow_up=False))
        == "low"
    )


def test_validation_rejects_dropped_number_and_negation() -> None:
    """Fail closed when protected values disappear from the analysis payload."""
    with pytest.raises(IndexValidationError):
        validate_analysis_output(
            _analysis(
                resolved_question="What is the Team annual payment?",
                parts=(
                    QueryPart(
                        part_id="p1",
                        text="What is the Team annual payment?",
                        answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                        search_queries=(
                            SearchQuery(
                                text="Team annual payment",
                                language="en",
                                role="english",
                            ),
                        ),
                    ),
                ),
                constraints=(),
            ),
            original_question="What is the Team annual payment of USD 240?",
        )

    with pytest.raises(IndexValidationError):
        validate_analysis_output(
            _analysis(
                resolved_question="Cancellation produces a refund.",
                parts=(
                    QueryPart(
                        part_id="p1",
                        text="Cancellation produces a refund.",
                        answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                        search_queries=(
                            SearchQuery(
                                text="Cancellation produces a refund.",
                                language="en",
                                role="english",
                            ),
                        ),
                    ),
                ),
                constraints=(),
            ),
            original_question="Cancellation does not produce a refund.",
        )


@pytest.mark.asyncio
async def test_stub_llm_preserves_negation_and_uses_router_effort() -> None:
    """Drive analysis through the fake provider without inventing product routing."""
    provider = StubLlmProvider()
    service = QueryAnalysisService(provider, model="gpt-6-luna")
    analysis, budget = await service.analyze(
        "Cancellation does not produce a refund of 100.",
        is_follow_up=False,
    )
    assert analysis.source_mode is SourceMode.KNOWLEDGE
    assert any(item.kind is ConstraintKind.NEGATION for item in analysis.constraints)
    assert "100" in " ".join(item.text for item in analysis.constraints)
    assert analysis.reasoning_effort == "none"
    assert budget.max_calls >= 2
    assert provider.efforts == ["none"]


@pytest.mark.asyncio
async def test_stub_llm_interaction_skips_parts() -> None:
    """Classify greetings as interaction without retrieval parts."""
    provider = StubLlmProvider()
    service = QueryAnalysisService(provider, model="gpt-6-luna")
    analysis, _budget = await service.analyze("Thanks for the help")
    assert analysis.source_mode is SourceMode.INTERACTION
    assert analysis.parts == ()


def _valid_lookup_analysis(question: str) -> QueryAnalysis:
    """Minimal documented-lookup analysis that passes Gate 1."""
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
        constraints=(),
    )


def _missing_requested_result_analysis(question: str) -> QueryAnalysis:
    """B1-shaped analysis that fails REQUESTED_RESULT_MISSING."""
    return QueryAnalysis(
        resolved_question=question,
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        constraints=(
            ConstraintMention(
                constraint_id="c_premise",
                kind=ConstraintKind.HYPOTHESIS,
                usage_role=ConstraintUsageRole.FACT_TO_VERIFY,
                text="7",
                provenance="user_question",
            ),
        ),
        parts=(
            QueryPart(
                part_id="p_verify",
                text="verify",
                answer_mode=PartAnswerMode.VERIFY_PREMISE,
                scoped_constraint_ids=("c_premise",),
                search_queries=(SearchQuery(text="verify", language="en", role="english"),),
            ),
        ),
    )


def _valid_b1_analysis(question: str) -> QueryAnalysis:
    """Canonical verify + documented result split."""
    return QueryAnalysis(
        resolved_question=question,
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        constraints=(
            ConstraintMention(
                constraint_id="c_premise",
                kind=ConstraintKind.HYPOTHESIS,
                usage_role=ConstraintUsageRole.FACT_TO_VERIFY,
                text="7",
                provenance="user_question",
            ),
            ConstraintMention(
                constraint_id="c_result",
                kind=ConstraintKind.ASSERTION,
                usage_role=ConstraintUsageRole.REQUESTED_RESULT,
                text="documented period total",
                provenance="user_question",
            ),
        ),
        parts=(
            QueryPart(
                part_id="p_verify",
                text="Verify premise",
                answer_mode=PartAnswerMode.VERIFY_PREMISE,
                scoped_constraint_ids=("c_premise",),
                search_queries=(SearchQuery(text="premise", language="en", role="english"),),
            ),
            QueryPart(
                part_id="p_result",
                text="Documented result",
                answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                scoped_constraint_ids=("c_result",),
                search_queries=(SearchQuery(text="result", language="en", role="english"),),
            ),
        ),
    )


class _ScriptedAnalysisProvider:
    """Return scripted QueryAnalysis results or typed failures in order."""

    def __init__(self, outcomes: list[Any]) -> None:
        """Queue scripted parse outcomes for sequential consumption."""
        self.outcomes = list(outcomes)
        self.calls = 0
        self.max_output_tokens: list[int] = []
        self.prompts: list[str] = []

    async def parse(self, **kwargs: Any) -> QueryAnalysis:
        """Consume the next scripted outcome."""
        self.calls += 1
        self.max_output_tokens.append(int(kwargs["max_output_tokens"]))
        self.prompts.append(str(kwargs["prompt"]))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return cast(QueryAnalysis, outcome)

    async def close(self) -> None:
        """Release no resources for this stub provider."""


@pytest.mark.asyncio
async def test_schema_failure_retries_once_then_succeeds() -> None:
    """SCHEMA_FAILURE triggers one typed retry that can recover."""
    question = "What is the CatalogItem period total?"
    provider = _ScriptedAnalysisProvider(
        [
            structured_failure(
                stage=FailureStage.PROVIDER,
                reason=FailureReason.SCHEMA_FAILURE,
                retryable=False,
                provider_attempts=1,
            ),
            _valid_lookup_analysis(question),
        ]
    )
    service = QueryAnalysisService(cast(LlmProvider, provider), model="stub", max_output_tokens=700)
    analysis, _budget = await service.analyze(question)
    assert analysis.source_mode is SourceMode.KNOWLEDGE
    assert provider.calls == 2
    assert service.analysis_attempts == 2
    assert service.analysis_retry_code == FailureReason.SCHEMA_FAILURE.value
    assert provider.max_output_tokens == [700, _retry_token_budget(700)]
    assert "contract codes=schema_failure" in provider.prompts[1]


@pytest.mark.asyncio
async def test_schema_failure_retry_then_error() -> None:
    """Second SCHEMA_FAILURE stays an honest soft-ERROR class failure."""
    provider = _ScriptedAnalysisProvider(
        [
            structured_failure(
                stage=FailureStage.PROVIDER,
                reason=FailureReason.SCHEMA_FAILURE,
                retryable=False,
                provider_attempts=1,
            ),
            structured_failure(
                stage=FailureStage.PROVIDER,
                reason=FailureReason.SCHEMA_FAILURE,
                retryable=False,
                provider_attempts=1,
            ),
        ]
    )
    service = QueryAnalysisService(cast(LlmProvider, provider), model="stub", max_output_tokens=32)
    with pytest.raises(StructuredFailure) as caught:
        await service.analyze("What is the blue widget capacity?")
    assert caught.value.info.reason is FailureReason.SCHEMA_FAILURE
    assert caught.value.info.stage is FailureStage.ANALYSIS
    assert provider.calls == 2
    assert service.analysis_attempts == 2


@pytest.mark.asyncio
async def test_requested_result_missing_typed_retry_succeeds() -> None:
    """REQUESTED_RESULT_MISSING recovers via one typed structure retry."""
    question = "Assuming CatalogItem rate is 7, what is the documented total?"
    provider = _ScriptedAnalysisProvider(
        [
            _missing_requested_result_analysis(question),
            _valid_b1_analysis(question),
        ]
    )
    service = QueryAnalysisService(cast(LlmProvider, provider), model="stub", max_output_tokens=700)
    analysis, _budget = await service.analyze(question)
    assert any(
        item.usage_role is ConstraintUsageRole.REQUESTED_RESULT for item in analysis.constraints
    )
    assert provider.calls == 2
    assert service.analysis_retry_code == (AnalysisStructureCode.REQUESTED_RESULT_MISSING.value)
    assert AnalysisStructureCode.REQUESTED_RESULT_MISSING.value in provider.prompts[1]


@pytest.mark.asyncio
async def test_repeated_structure_failure_maps_to_domain_invariant() -> None:
    """Repeated structure failure stays DOMAIN_INVARIANT, never INTERNAL."""
    from app.failures import map_legacy_index_validation_message

    question = "Assuming CatalogItem rate is 7, is that correct?"
    provider = _ScriptedAnalysisProvider(
        [
            _missing_requested_result_analysis(question),
            _missing_requested_result_analysis(question),
        ]
    )
    service = QueryAnalysisService(cast(LlmProvider, provider), model="stub", max_output_tokens=700)
    with pytest.raises(IndexValidationError) as caught:
        await service.analyze(question)
    assert caught.value.args[0] == AnalysisStructureCode.REQUESTED_RESULT_MISSING.value
    mapped = map_legacy_index_validation_message(
        str(caught.value),
        stage=FailureStage.ANALYSIS,
    )
    assert mapped.info.reason is FailureReason.DOMAIN_INVARIANT
    assert mapped.info.reason.value != FailureReason.INTERNAL.value
    assert provider.calls == 2
    assert service.analysis_attempts == 2


@pytest.mark.asyncio
async def test_analysis_contract_retry_at_most_once() -> None:
    """A third SCHEMA_FAILURE is never attempted."""
    fail = structured_failure(
        stage=FailureStage.PROVIDER,
        reason=FailureReason.SCHEMA_FAILURE,
        retryable=False,
        provider_attempts=1,
    )
    provider = _ScriptedAnalysisProvider([fail, fail, fail])
    service = QueryAnalysisService(cast(LlmProvider, provider), model="stub", max_output_tokens=32)
    with pytest.raises(StructuredFailure):
        await service.analyze("What is the blue widget capacity?")
    assert provider.calls == 2
    assert service.analysis_attempts == 2
    assert len(provider.outcomes) == 1


def test_unpublished_ask_as_documented_lookup_validates() -> None:
    """K06-class: unknown/unpublished corpus asks use documented_lookup, not error→abstain."""
    question = "What is FlowDesk's unpublished uptime SLA percentage?"
    analysis = QueryAnalysis(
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
                search_queries=(
                    SearchQuery(
                        text="FlowDesk unpublished uptime SLA percentage",
                        language="en",
                        role="english",
                    ),
                ),
            ),
        ),
    )
    out = validate_analysis_output(analysis, original_question=question)
    assert out.parts[0].answer_mode is PartAnswerMode.DOCUMENTED_LOOKUP
    assert out.parts[0].scoped_constraint_ids == ()


@pytest.mark.asyncio
async def test_fact_to_verify_unscoped_retry_hint_points_to_documented_lookup() -> None:
    """Typed retry for FACT_TO_VERIFY_UNSCOPED must steer toward documented_lookup."""
    question = "What is FlowDesk's unpublished uptime SLA percentage?"
    bad = QueryAnalysis(
        resolved_question=question,
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.KNOWLEDGE,
        goals=("explain",),
        constraints=(
            ConstraintMention(
                constraint_id="c_premise",
                kind=ConstraintKind.HYPOTHESIS,
                usage_role=ConstraintUsageRole.FACT_TO_VERIFY,
                text="unpublished SLA exists",
                provenance="user_question",
            ),
            ConstraintMention(
                constraint_id="c_result",
                kind=ConstraintKind.ASSERTION,
                usage_role=ConstraintUsageRole.REQUESTED_RESULT,
                text="SLA percentage",
                provenance="user_question",
            ),
        ),
        parts=(
            # fact_to_verify never scoped to a verify_premise part → FACT_TO_VERIFY_UNSCOPED
            QueryPart(
                part_id="p_lookup",
                text=question,
                answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                scoped_constraint_ids=("c_result",),
                search_queries=(
                    SearchQuery(
                        text="FlowDesk unpublished uptime SLA",
                        language="en",
                        role="english",
                    ),
                ),
            ),
        ),
    )
    provider = _ScriptedAnalysisProvider([bad, _valid_lookup_analysis(question)])
    service = QueryAnalysisService(cast(LlmProvider, provider), model="stub", max_output_tokens=700)
    analysis, _budget = await service.analyze(question)
    assert analysis.parts[0].answer_mode is PartAnswerMode.DOCUMENTED_LOOKUP
    assert service.analysis_retry_code == AnalysisStructureCode.FACT_TO_VERIFY_UNSCOPED.value
    assert "documented_lookup" in provider.prompts[1]
    assert AnalysisStructureCode.FACT_TO_VERIFY_UNSCOPED.value in provider.prompts[1]
