"""Run risk-based semantic verification and a single structured repair."""

from __future__ import annotations

from importlib.resources import files
from typing import Literal

from app.constants import VERIFIER_MAX_OUTPUT_TOKENS
from app.conversation.memory import (
    HistoryLabel,
    format_user_history_evidence_block,
    user_history_allowlist,
)
from app.domain.enums import AnswerStatus
from app.failures import (
    FailureReason,
    FailureStage,
    StructuredFailure,
    recontextualize_failure,
    structured_failure,
)
from app.indexing.errors import IndexValidationError
from app.providers.llm import LlmProvider, ParseMetadataSink, ServiceTier
from app.providers.structured_budget import (
    is_max_output_tokens_incomplete,
    retry_token_budget,
)
from app.services.answer_schemas import StructuredAnswer, VerifierResult
from app.services.evidence_schemas import EvidenceLabel
from app.texts.answering import VALIDATION_NEW_EVIDENCE
from app.texts.prompt_assembly import (
    SECTION_ANSWER,
    SECTION_EVIDENCE,
    SECTION_EVIDENCE_LABELS,
    SECTION_ISSUES,
    SECTION_ORIGINAL_ANSWER,
    SECTION_QUERY_PLAN,
    SECTION_UNSUPPORTED_NUMERALS,
)
from app.understanding.schemas import QueryAnalysis
from app.validation.claims import claim_refs
from app.validation.numbers import strip_unattested_numerals, unattested_numerals
from app.validation.pipeline import ValidationIssue

_VERIFY_PROMPT = (
    files("app.prompts").joinpath("verify_claims.txt").read_text(encoding="utf-8").strip()
)
_REPAIR_PROMPT = (
    files("app.prompts").joinpath("repair_answer.txt").read_text(encoding="utf-8").strip()
)

_VERIFIER_TAGS = frozenset(
    {
        "critical_policy",
        "numeric_or_unit_sensitive",
        "negative_or_exception_rule",
        "multi_source",
        "conflicting_evidence",
        "exhaustive_claim",
        "derived_calculation",
        "history_knowledge_comparison",
        "ambiguous_scope",
        "high_risk_retrieval",
    }
)


def should_verify(analysis: QueryAnalysis, answer: StructuredAnswer) -> bool:
    """Call the verifier for risk-tagged answers or any published factual claims.

    Absence claims and ordinary answered/partial claims always verify so
    unsupported absence prose cannot skip the semantic gate when
    deterministic validators only see SUPPORTS + fact-typed claims.
    """
    if not answer.claims:
        return False
    if any(claim.claim_type == "absence" for claim in answer.claims):
        return True
    if answer.proposed_status in {AnswerStatus.ANSWERED, AnswerStatus.PARTIAL}:
        return True
    if any(tag in _VERIFIER_TAGS for tag in analysis.risk_tags):
        return True
    return any(claim.risk_tags for claim in answer.claims)


class VerificationService:
    """Verify risk-tagged answers and optionally repair once."""

    def __init__(
        self,
        provider: LlmProvider,
        *,
        model: str,
        verifier_max_output_tokens: int = VERIFIER_MAX_OUTPUT_TOKENS,
        repair_max_output_tokens: int = 1500,
        service_tier: ServiceTier | None = None,
        on_metadata_verify: ParseMetadataSink | None = None,
        on_metadata_repair: ParseMetadataSink | None = None,
    ) -> None:
        """Retain provider budgets for verifier and repair calls."""
        self._provider = provider
        self._model = model
        self._verifier_max = verifier_max_output_tokens
        self._repair_max = repair_max_output_tokens
        self._service_tier = service_tier
        self._on_metadata_verify = on_metadata_verify
        self._on_metadata_repair = on_metadata_repair
        self.verifier_attempts: int = 0
        self.verifier_budget_recovery: bool = False

    async def verify(
        self,
        analysis: QueryAnalysis,
        answer: StructuredAnswer,
        labels: tuple[EvidenceLabel, ...],
        history_labels: tuple[HistoryLabel, ...] = (),
    ) -> VerifierResult | None:
        """Skip or run the medium-effort semantic verifier.

        At most one budget recovery is allowed for OUTPUT_INCOMPLETE with
        incomplete_reason=max_output_tokens. Other failures stay fail-closed.
        """
        if not should_verify(analysis, answer):
            return None
        history_block = format_user_history_evidence_block(history_labels)
        prompt = (
            _VERIFY_PROMPT.format(reasoning_effort="medium")
            + SECTION_QUERY_PLAN
            + analysis.model_dump_json()
            + SECTION_ANSWER
            + answer.model_dump_json()
            + history_block
            + SECTION_EVIDENCE
            + "\n".join(f"{label.label}|{label.excerpt}" for label in labels)
        )
        self.verifier_attempts = 0
        self.verifier_budget_recovery = False
        token_budget = self._verifier_max
        last_failure: StructuredFailure | None = None
        for attempt in range(1, 3):
            self.verifier_attempts = attempt
            try:
                return await self._provider.parse(
                    model=self._model,
                    prompt=prompt,
                    schema=VerifierResult,
                    reasoning_effort="medium",
                    max_output_tokens=token_budget,
                    service_tier=self._service_tier,
                    on_metadata=self._on_metadata_verify,
                )
            except StructuredFailure as exc:
                last_failure = recontextualize_failure(exc, FailureStage.VERIFIER)
                if attempt >= 2 or not is_max_output_tokens_incomplete(exc):
                    raise last_failure from exc
                self.verifier_budget_recovery = True
                token_budget = retry_token_budget(self._verifier_max)
                continue
            except Exception as exc:  # noqa: BLE001
                raise structured_failure(
                    stage=FailureStage.VERIFIER,
                    reason=FailureReason.INTERNAL,
                    retryable=False,
                ) from exc
        assert last_failure is not None
        raise last_failure

    async def repair(
        self,
        analysis: QueryAnalysis,
        answer: StructuredAnswer,
        *,
        labels: tuple[EvidenceLabel, ...],
        issues: tuple[ValidationIssue, ...] | tuple[str, ...],
        allowed_refs: frozenset[str],
        history_labels: tuple[HistoryLabel, ...] = (),
    ) -> StructuredAnswer:
        """Run one repair call and reject any newly invented evidence IDs."""
        issue_payload = [
            issue.code if isinstance(issue, ValidationIssue) else str(issue) for issue in issues
        ]
        numeric_issues = any(
            "number" in issue.lower() or issue.endswith("number_invalid") for issue in issue_payload
        )
        repair_effort: Literal["none", "low", "medium"] = "medium" if numeric_issues else "low"
        label_map = {label.label: label for label in labels}
        history_map = {label.label: label for label in history_labels}
        effective_allowed = allowed_refs | user_history_allowlist(history_labels)
        unsupported = unattested_numerals(answer, label_map, history_labels=history_map)
        unsupported_block = ""
        if unsupported:
            unsupported_block = SECTION_UNSUPPORTED_NUMERALS + "\n".join(
                f"{claim_id}: {', '.join(nums)}" for claim_id, nums in unsupported
            )
        history_block = format_user_history_evidence_block(history_labels)
        prompt = (
            _REPAIR_PROMPT.format(reasoning_effort=repair_effort)
            + SECTION_ISSUES
            + "\n".join(issue_payload)
            + unsupported_block
            + SECTION_ORIGINAL_ANSWER
            + answer.model_dump_json()
            + SECTION_QUERY_PLAN
            + analysis.model_dump_json()
            + history_block
            + SECTION_EVIDENCE_LABELS
            + "\n".join(
                f"{label.label}|support={label.support.value}|"
                f"{label.document_id}#{label.section_anchor}|{label.excerpt}"
                for label in labels
            )
        )
        try:
            repaired = await self._provider.parse(
                model=self._model,
                prompt=prompt,
                schema=StructuredAnswer,
                reasoning_effort=repair_effort,
                max_output_tokens=self._repair_max,
                service_tier=self._service_tier,
                on_metadata=self._on_metadata_repair,
            )
        except StructuredFailure as exc:
            raise recontextualize_failure(exc, FailureStage.REPAIR) from exc
        except Exception as exc:  # noqa: BLE001
            raise structured_failure(
                stage=FailureStage.REPAIR,
                reason=FailureReason.INTERNAL,
                retryable=False,
            ) from exc

        new_refs = claim_refs(repaired.claims) | frozenset(repaired.conflicting_evidence_ids)
        if not new_refs.issubset(effective_allowed):
            raise IndexValidationError(VALIDATION_NEW_EVIDENCE)
        # Deterministic enforcement of "delete unsupported literals" after the LLM rewrite.
        if numeric_issues or unsupported:
            repaired = strip_unattested_numerals(repaired, label_map, history_labels=history_map)
            new_refs = claim_refs(repaired.claims) | frozenset(repaired.conflicting_evidence_ids)
            if not new_refs.issubset(effective_allowed):
                raise IndexValidationError(VALIDATION_NEW_EVIDENCE)
        return repaired
