"""Generate structured answers from labeled packed evidence."""

from __future__ import annotations

from importlib.resources import files

from app.conversation.memory import HistoryLabel, format_user_history_evidence_block
from app.failures import (
    FailureReason,
    FailureStage,
    StructuredFailure,
    recontextualize_failure,
    structured_failure,
)
from app.providers.llm import Effort, LlmProvider, ParseMetadataSink, ServiceTier
from app.providers.structured_budget import (
    is_max_output_tokens_incomplete,
    retry_token_budget,
)
from app.services.answer_schemas import StructuredAnswer
from app.services.evidence_schemas import EvidenceAssessment, EvidenceLabel
from app.texts.prompt_assembly import (
    SECTION_ANSWER_LANGUAGE,
    SECTION_ASSESSMENT,
    SECTION_EVIDENCE_LABELS,
    SECTION_PUBLISHABLE_PART_IDS,
    SECTION_QUERY_PLAN,
)
from app.understanding.schemas import QueryAnalysis

_PROMPT = files("app.prompts").joinpath("generate_answer.txt").read_text(encoding="utf-8").strip()

_HIGH_RISK = frozenset(
    {
        "critical_policy",
        "numeric_or_unit_sensitive",
        "conflicting_evidence",
        "multi_source",
        "derived_calculation",
        "negative_or_exception_rule",
    }
)


def select_answer_effort(analysis: QueryAnalysis, assessment: EvidenceAssessment) -> Effort:
    """Raise answer effort for high-risk multi-source or conflict turns."""
    if any(tag in _HIGH_RISK for tag in analysis.risk_tags):
        return "medium"
    if any(part.support.value == "conflicting" for part in assessment.parts):
        return "medium"
    if len(analysis.parts) >= 2 and "multi_source" in analysis.risk_tags:
        return "medium"
    return "low"


def _answer_recovery_allowed(exc: BaseException) -> bool:
    """True for one-shot answer recovery: max_output_tokens incomplete or schema failure."""
    if is_max_output_tokens_incomplete(exc):
        return True
    return isinstance(exc, StructuredFailure) and exc.info.reason is FailureReason.SCHEMA_FAILURE


class AnsweringService:
    """Produce a structured answer proposal without publishing citations."""

    def __init__(
        self,
        provider: LlmProvider,
        *,
        model: str,
        max_output_tokens: int = 1500,
        service_tier: ServiceTier | None = None,
        on_metadata: ParseMetadataSink | None = None,
    ) -> None:
        """Retain the provider and answer output budget."""
        self._provider = provider
        self._model = model
        self._max_output_tokens = max_output_tokens
        self._service_tier = service_tier
        self._on_metadata = on_metadata
        self.answer_attempts: int = 0
        self.answer_budget_recovery: bool = False
        self.answer_schema_recovery: bool = False

    async def generate(
        self,
        analysis: QueryAnalysis,
        *,
        labels: tuple[EvidenceLabel, ...],
        assessment: EvidenceAssessment,
        effort: Effort | None = None,
        allowed_part_ids: frozenset[str] | None = None,
        history_labels: tuple[HistoryLabel, ...] = (),
    ) -> StructuredAnswer:
        """Call the answer model with plan, labels, and assessment context.

        When ``allowed_part_ids`` is provided (B1-active turns), it is an
        authoritative internal allowlist; claims outside it are stripped later.
        USER history labels are included so conversation-kind claims can cite H-ids.

        At most one recovery re-parse is allowed for OUTPUT_INCOMPLETE(max_output_tokens)
        or SCHEMA_FAILURE (mirrors verifier / analysis bounded recovery).
        """
        chosen = effort or select_answer_effort(analysis, assessment)
        allowlist_block = ""
        if allowed_part_ids is not None:
            ordered = ", ".join(sorted(allowed_part_ids)) if allowed_part_ids else "(none)"
            allowlist_block = SECTION_PUBLISHABLE_PART_IDS + ordered
        history_block = format_user_history_evidence_block(history_labels)
        prompt = (
            _PROMPT.format(reasoning_effort=chosen)
            + SECTION_ANSWER_LANGUAGE
            + analysis.answer_language
            + SECTION_QUERY_PLAN
            + analysis.model_dump_json()
            + SECTION_ASSESSMENT
            + assessment.model_dump_json()
            + allowlist_block
            + history_block
            + SECTION_EVIDENCE_LABELS
            + "\n".join(
                f"{label.label}|support={label.support.value}|"
                f"{label.document_id}#{label.section_anchor}|{label.excerpt}"
                for label in labels
            )
        )
        self.answer_attempts = 0
        self.answer_budget_recovery = False
        self.answer_schema_recovery = False
        token_budget = self._max_output_tokens
        last_failure: StructuredFailure | None = None
        for attempt in range(1, 3):
            self.answer_attempts = attempt
            try:
                return await self._provider.parse(
                    model=self._model,
                    prompt=prompt,
                    schema=StructuredAnswer,
                    reasoning_effort=chosen,
                    max_output_tokens=token_budget,
                    service_tier=self._service_tier,
                    on_metadata=self._on_metadata,
                )
            except StructuredFailure as exc:
                last_failure = recontextualize_failure(exc, FailureStage.ANSWER)
                if attempt >= 2 or not _answer_recovery_allowed(exc):
                    raise last_failure from exc
                if is_max_output_tokens_incomplete(exc):
                    self.answer_budget_recovery = True
                else:
                    self.answer_schema_recovery = True
                token_budget = retry_token_budget(self._max_output_tokens)
                continue
            except Exception as exc:  # noqa: BLE001
                raise structured_failure(
                    stage=FailureStage.ANSWER,
                    reason=FailureReason.INTERNAL,
                    retryable=False,
                ) from exc
        assert last_failure is not None
        raise last_failure
