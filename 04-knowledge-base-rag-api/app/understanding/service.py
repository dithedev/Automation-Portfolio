"""Run one structured query-analysis call with effort routing."""

from __future__ import annotations

from importlib.resources import files

from app.constants import ANALYSIS_MAX_OUTPUT_TOKENS
from app.failures import (
    FailureReason,
    FailureStage,
    StructuredFailure,
    recontextualize_failure,
)
from app.indexing.errors import IndexValidationError
from app.providers.llm import (
    Effort,
    LlmProvider,
    ParseCallMetadata,
    ParseMetadataSink,
    ServiceTier,
)
from app.providers.structured_budget import (
    is_max_output_tokens_incomplete,
    retry_token_budget,
)
from app.texts.prompt_assembly import (
    ANALYSIS_CONTRACT_RETRY_GENERIC_HINT,
    ANALYSIS_CONTRACT_RETRY_PREFIX,
    ANALYSIS_CONTRACT_RETRY_UNSCOPED_HINT,
    ANALYSIS_MEMORY_PREAMBLE,
    SECTION_USER_QUESTION,
)
from app.understanding.codes import AnalysisStructureCode
from app.understanding.risk_router import (
    CallBudget,
    TurnSignals,
    select_analysis_effort,
    select_call_budget,
)
from app.understanding.schemas import QueryAnalysis
from app.understanding.validation import (
    collect_b1_structure_violations,
    normalize_inert_b1_roles,
    validate_analysis_input,
    validate_analysis_output,
)

_PROMPT = files("app.prompts").joinpath("analyze_query.txt").read_text(encoding="utf-8").strip()

_STRUCTURE_CODES = frozenset(code.value for code in AnalysisStructureCode)
_SCHEMA_FAILURE_CODE = FailureReason.SCHEMA_FAILURE.value
_OUTPUT_INCOMPLETE_CODE = FailureReason.OUTPUT_INCOMPLETE.value


def _retry_token_budget(base: int) -> int:
    """Raise the output budget once for a typed analysis-contract recovery."""
    return retry_token_budget(base)


def _contract_failure_code(exc: BaseException) -> str | None:
    """Return a typed retry code for schema, budget-incomplete, or structure failures."""
    if isinstance(exc, StructuredFailure):
        if exc.info.reason is FailureReason.SCHEMA_FAILURE:
            return _SCHEMA_FAILURE_CODE
        if is_max_output_tokens_incomplete(exc):
            return _OUTPUT_INCOMPLETE_CODE
        return None
    if isinstance(exc, IndexValidationError):
        message = str(exc)
        if message in _STRUCTURE_CODES:
            return message
    return None


class QueryAnalysisService:
    """Produce a validated retrieval plan without answering product questions."""

    def __init__(
        self,
        provider: LlmProvider,
        *,
        model: str,
        max_output_tokens: int = ANALYSIS_MAX_OUTPUT_TOKENS,
        service_tier: ServiceTier | None = None,
        on_metadata: ParseMetadataSink | None = None,
    ) -> None:
        """Retain the provider, output budget, and request-local tier/sink."""
        self._provider = provider
        self._model = model
        self._max_output_tokens = max_output_tokens
        self._service_tier = service_tier
        self._external_on_metadata = on_metadata
        self.parse_metadata: ParseCallMetadata | None = None
        self.analysis_attempts: int = 0
        self.analysis_retry_code: str | None = None

    def _on_metadata(self, metadata: ParseCallMetadata) -> None:
        """Retain request-local metadata and forward to an optional outer sink."""
        self.parse_metadata = metadata
        if self._external_on_metadata is not None:
            self._external_on_metadata(metadata)

    async def _parse_once(
        self,
        *,
        prompt: str,
        effort: Effort,
        max_output_tokens: int,
    ) -> QueryAnalysis:
        """Run one physical provider parse and recontextualize provider failures."""
        try:
            raw = await self._provider.parse(
                model=self._model,
                prompt=prompt,
                schema=QueryAnalysis,
                reasoning_effort=effort,
                max_output_tokens=max_output_tokens,
                service_tier=self._service_tier,
                on_metadata=self._on_metadata,
            )
        except StructuredFailure as exc:
            raise recontextualize_failure(exc, FailureStage.ANALYSIS) from exc
        return raw

    async def analyze(
        self,
        question: str,
        *,
        is_follow_up: bool = False,
        message_count: int = 1,
        memory_block: str | None = None,
    ) -> tuple[QueryAnalysis, CallBudget]:
        """Validate input, choose effort, call the provider, and validate output.

        At most one typed recovery retry is allowed for SCHEMA_FAILURE,
        OUTPUT_INCOMPLETE(max_output_tokens), or a confirmed AnalysisStructureCode.
        """
        text = validate_analysis_input(question)
        signals = TurnSignals(
            question_chars=len(text),
            message_count=message_count,
            is_follow_up=is_follow_up,
        )
        effort: Effort = select_analysis_effort(signals)
        budget = select_call_budget(signals, analysis_effort=effort)
        prompt = _PROMPT.format(reasoning_effort=effort)
        if memory_block:
            prompt += ANALYSIS_MEMORY_PREAMBLE + memory_block
        prompt += SECTION_USER_QUESTION + text

        self.analysis_attempts = 0
        self.analysis_retry_code = None
        token_budget = self._max_output_tokens
        last_failure: BaseException | None = None

        for attempt in range(1, 3):
            self.analysis_attempts = attempt
            raw: QueryAnalysis | None = None
            try:
                raw = await self._parse_once(
                    prompt=prompt,
                    effort=effort,
                    max_output_tokens=token_budget,
                )
                analysis = validate_analysis_output(raw, original_question=text)
            except (StructuredFailure, IndexValidationError) as exc:
                last_failure = exc
                code = _contract_failure_code(exc)
                if code is None or attempt >= 2:
                    raise
                self.analysis_retry_code = code
                token_budget = _retry_token_budget(self._max_output_tokens)
                # Prefer the full B1 violation set so the retry cannot oscillate
                # between first-raised structure codes across attempts.
                violation_codes: tuple[str, ...] = ()
                if raw is not None:
                    violation_codes = collect_b1_structure_violations(
                        normalize_inert_b1_roles(raw)
                    )
                codes_for_hint = violation_codes or ((code,) if code else ())
                hint = ANALYSIS_CONTRACT_RETRY_GENERIC_HINT
                if AnalysisStructureCode.FACT_TO_VERIFY_UNSCOPED.value in codes_for_hint:
                    hint = ANALYSIS_CONTRACT_RETRY_UNSCOPED_HINT
                prompt = (
                    prompt
                    + ANALYSIS_CONTRACT_RETRY_PREFIX
                    + ",".join(codes_for_hint)
                    + "."
                    + hint
                )
                continue

            analysis = analysis.model_copy(update={"reasoning_effort": effort})
            post_signals = TurnSignals(
                question_chars=len(text),
                message_count=message_count,
                is_follow_up=is_follow_up,
                part_count=max(1, len(analysis.parts)),
                ambiguity_count=len(analysis.ambiguities),
                risk_tag_count=len(analysis.risk_tags),
                source_mode=analysis.source_mode.value,
            )
            budget = select_call_budget(post_signals, analysis_effort=effort)
            return analysis, budget

        assert last_failure is not None
        raise last_failure
