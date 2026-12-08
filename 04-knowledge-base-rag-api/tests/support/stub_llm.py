"""Test-only structured LLM stub (not a product Fake mode)."""

import re
from typing import TypeVar
from uuid import UUID

from pydantic import BaseModel

from app.constants import SUMMARY_SCHEMA_VERSION
from app.conversation.schemas import (
    ConversationSummaryContent,
    ProvenancedSlot,
    SlotPolarity,
)
from app.domain.enums import AnswerStatus
from app.evaluation.usage import TokenUsage
from app.indexing.errors import IndexValidationError
from app.providers.llm import (
    Effort,
    ParseCallMetadata,
    ParseMetadataSink,
    ServiceTier,
)
from app.services.answer_schemas import AnswerClaim, StructuredAnswer, VerifierResult
from app.services.direct_grounded import DirectGroundedResult, EscalateReason
from app.services.evidence_schemas import EvidenceAssessment, EvidenceSupport, PartAssessment
from app.texts.answering import ANSWER_PROVIDER_FAILED, ASSESSMENT_PROVIDER_FAILED
from app.texts.understanding import ANALYSIS_PROVIDER_FAILED
from app.understanding.schemas import (
    ConstraintKind,
    ConstraintMention,
    ConstraintUsageRole,
    PartAnswerMode,
    QueryAnalysis,
    QueryPart,
    RiskTag,
    SearchQuery,
    SourceMode,
)

ModelT = TypeVar("ModelT", bound=BaseModel)

_GREETING = re.compile(r"^\s*(hi|hello|hey|thanks|thank you|help)\b", re.IGNORECASE)
_NUMBER = re.compile(r"\b\d+(?:[.,]\d+)?\b")
_NEGATION = re.compile(
    r"\b(?:not|never|no|without|except|excluding|cannot|can't|won't)\b",
    re.IGNORECASE,
)
_CORRECTION = re.compile(
    r"\b(?:actually|correction|instead|i meant|rather)\b",
    re.IGNORECASE,
)
_HYPOTHESIS = re.compile(
    r"\b(?:maybe|perhaps|might|possibly|i think|hypothesis|"
    r"now that|assuming|given that|suppose|supposing)\b",
    re.IGNORECASE,
)
_PRIOR_SLOT = re.compile(
    r"(?:entity|condition|topic)\[(?P<polarity>\w+)\]\s+scope=(?P<scope>\S+)\s+"
    r"msg=(?P<mid>[0-9a-fA-F-]{36})\s+quote=(?P<quote>.*?)\s+text=(?P<text>.*)$"
)
_TOPIC_QUESTION = re.compile(
    r"\b(?:what|how|which|when|where|why|does|do|is|are)\b|\?",
    re.IGNORECASE,
)
_CYRILLIC = re.compile(r"[\u0400-\u04FF]")
_LABEL = re.compile(r"\b(S\d+)\b")
_AND_SPLIT = re.compile(r"\b(?:and|;)\b", re.IGNORECASE)


def _parse_prior_slot_line(line: str) -> ProvenancedSlot | None:
    """Recover a provenanced slot from compact summary serialization."""
    match = _PRIOR_SLOT.search(line.strip())
    if match is None:
        return None
    quote = match.group("quote").strip()
    if quote.startswith("'") and quote.endswith("'"):
        quote = quote[1:-1]
    scope = match.group("scope")
    try:
        polarity = SlotPolarity(match.group("polarity"))
    except ValueError:
        polarity = SlotPolarity.ASSERTION
    return ProvenancedSlot(
        message_id=UUID(match.group("mid")),
        quote=quote or "x",
        polarity=polarity,
        scope_key=None if scope == "-" else scope,
        text=(match.group("text") or quote or "user statement")[:500],
    )


class StubLlmProvider:
    """Route schema requests to deterministic analysis and answer fixtures for pytest."""

    def __init__(self, *, fail_on_call: int | None = None) -> None:
        """Optionally fail one numbered call for error-path tests."""
        self.calls = 0
        self.efforts: list[Effort] = []
        self.service_tiers: list[ServiceTier | None] = []
        self._fail_on_call = fail_on_call
        self.last_usage: TokenUsage | None = None
        self.usage_events: list[TokenUsage] = []

    async def parse(
        self,
        *,
        model: str,
        prompt: str,
        schema: type[ModelT],
        reasoning_effort: Effort,
        max_output_tokens: int,
        service_tier: ServiceTier | None = None,
        on_metadata: ParseMetadataSink | None = None,
    ) -> ModelT:
        """Return a schema-compatible object derived from the prompt text."""
        del model, max_output_tokens
        self.calls += 1
        self.efforts.append(reasoning_effort)
        self.service_tiers.append(service_tier)
        usage = TokenUsage(
            input_tokens=max(1, len(prompt) // 4),
            output_tokens=64,
            reasoning_tokens=0,
            cached_tokens=0,
        )
        self.last_usage = usage
        self.usage_events.append(usage)
        if on_metadata is not None:
            # Match production fail-safe: sink exceptions must not break parse.
            try:
                served = service_tier if service_tier is not None else "default"
                on_metadata(
                    ParseCallMetadata(
                        requested_service_tier=service_tier,
                        served_service_tier=served,
                        provider_attempts=1,
                        usage=usage,
                        llm_stage=None,
                    )
                )
            except Exception:
                pass
        if self.calls == self._fail_on_call:
            if schema is QueryAnalysis:
                raise IndexValidationError(ANALYSIS_PROVIDER_FAILED)
            if schema is EvidenceAssessment:
                raise IndexValidationError(ASSESSMENT_PROVIDER_FAILED)
            raise IndexValidationError(ANSWER_PROVIDER_FAILED)

        if schema is QueryAnalysis:
            return self._analysis(prompt, reasoning_effort)  # type: ignore[return-value]
        if schema is DirectGroundedResult:
            return self._direct(prompt, reasoning_effort)  # type: ignore[return-value]
        if schema is EvidenceAssessment:
            return self._assessment(prompt)  # type: ignore[return-value]
        if schema is StructuredAnswer:
            return self._answer(prompt)  # type: ignore[return-value]
        if schema is VerifierResult:
            return self._verify(prompt)  # type: ignore[return-value]
        if schema is ConversationSummaryContent:
            return self._summary(prompt)  # type: ignore[return-value]
        raise IndexValidationError(ANALYSIS_PROVIDER_FAILED)

    def _question(self, prompt: str) -> str:
        """Recover the user question embedded in a prompt template."""
        if "User question:" in prompt:
            return prompt.split("User question:", 1)[1].strip()
        if "Query plan:" in prompt:
            return prompt.split("Query plan:", 1)[1][:200].strip()
        return prompt.strip() or "What is the Team annual payment?"

    def _analysis(self, prompt: str, reasoning_effort: Effort) -> QueryAnalysis:
        """Synthesize a valid QueryAnalysis without network access."""
        question = self._question(prompt)
        if _GREETING.match(question):
            return QueryAnalysis(
                resolved_question=question,
                detected_language="en",
                answer_language="en",
                source_mode=SourceMode.INTERACTION,
                goals=("other",),
                parts=(),
                reasoning_effort=reasoning_effort,
            )

        detected = "ru" if _CYRILLIC.search(question) else "en"
        english = (
            "What is the Team annual payment?"
            if detected == "ru" and "Team" in question
            else question
        )
        constraints: list[ConstraintMention] = []
        if _NEGATION.search(question):
            constraints.append(
                ConstraintMention(
                    constraint_id="c_negation",
                    kind=ConstraintKind.NEGATION,
                    usage_role=ConstraintUsageRole.OTHER,
                    text=next(iter(_NEGATION.findall(question))),
                    provenance="user_question",
                )
            )

        is_hypothesis = bool(_HYPOTHESIS.search(question))
        if _CORRECTION.search(question) and not is_hypothesis:
            number_kind = ConstraintKind.CORRECTION
            number_role = ConstraintUsageRole.OTHER
        elif is_hypothesis:
            number_kind = ConstraintKind.HYPOTHESIS
            number_role = ConstraintUsageRole.FACT_TO_VERIFY
        else:
            number_kind = ConstraintKind.ASSERTION
            number_role = ConstraintUsageRole.FILTER

        numbers = _NUMBER.findall(question)
        if is_hypothesis:
            premise_text = numbers[0] if numbers else "premise"
            constraints.append(
                ConstraintMention(
                    constraint_id="c_premise",
                    kind=ConstraintKind.HYPOTHESIS,
                    usage_role=ConstraintUsageRole.FACT_TO_VERIFY,
                    text=premise_text,
                    provenance="user_question",
                )
            )
            constraints.append(
                ConstraintMention(
                    constraint_id="c_result",
                    kind=ConstraintKind.ASSERTION,
                    usage_role=ConstraintUsageRole.REQUESTED_RESULT,
                    text="documented current value",
                    provenance="user_question",
                )
            )
            parts = [
                QueryPart(
                    part_id="p_verify",
                    text=f"Verify premise {premise_text}",
                    answer_mode=PartAnswerMode.VERIFY_PREMISE,
                    scoped_constraint_ids=("c_premise",),
                    search_queries=(
                        SearchQuery(text=question, language=detected, role="original"),
                        SearchQuery(text=english, language="en", role="english"),
                    ),
                ),
                QueryPart(
                    part_id="p_result",
                    text="Documented current value",
                    answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                    scoped_constraint_ids=("c_result",),
                    search_queries=(SearchQuery(text=english, language="en", role="english"),),
                ),
            ]
        else:
            for index, number in enumerate(numbers, start=1):
                constraints.append(
                    ConstraintMention(
                        constraint_id=f"c_num_{index}",
                        kind=number_kind,
                        usage_role=number_role,
                        text=number,
                        provenance="user_question",
                    )
                )
            parts = []
            segments = [
                segment.strip() for segment in _AND_SPLIT.split(question) if segment.strip()
            ]
            if len(segments) >= 2 and len(question) > 40:
                for index, segment in enumerate(segments[:6], start=1):
                    parts.append(
                        QueryPart(
                            part_id=f"p{index}",
                            text=segment,
                            answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                            search_queries=(
                                SearchQuery(text=segment, language=detected, role="original"),
                                SearchQuery(text=segment, language="en", role="english"),
                            ),
                        )
                    )
            else:
                parts.append(
                    QueryPart(
                        part_id="p1",
                        text=question,
                        answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                        search_queries=(
                            SearchQuery(text=question, language=detected, role="original"),
                            SearchQuery(text=english, language="en", role="english"),
                        ),
                    )
                )

        risk_tags: list[RiskTag] = []
        if _NUMBER.search(question):
            risk_tags.append("numeric_or_unit_sensitive")
        if _NEGATION.search(question):
            risk_tags.append("negative_or_exception_rule")
        if len(parts) >= 2:
            risk_tags.append("multi_source")

        return QueryAnalysis(
            resolved_question=english if detected == "ru" else question,
            detected_language=detected,
            answer_language=detected,
            source_mode=SourceMode.KNOWLEDGE,
            goals=("explain",),
            parts=tuple(parts),
            constraints=tuple(constraints),
            risk_tags=tuple(risk_tags),
            reasoning_effort=reasoning_effort,
        )

    def _labels(self, prompt: str) -> list[str]:
        """Extract backend S-labels from the prompt body."""
        if "Evidence labels:" in prompt:
            section = prompt.split("Evidence labels:", 1)[1]
            if "\n\n" in section:
                section = section.split("\n\n", 1)[0]
            return list(dict.fromkeys(_LABEL.findall(section)))
        if "Candidates:" in prompt:
            section = prompt.split("Candidates:", 1)[1]
            return list(dict.fromkeys(_LABEL.findall(section)))
        return list(dict.fromkeys(_LABEL.findall(prompt)))

    def _direct(self, prompt: str, reasoning_effort: Effort) -> DirectGroundedResult:
        """Build one retrieve-first grounded result or a typed escalate."""
        analysis = self._analysis(prompt, reasoning_effort)
        question = self._question(prompt)
        escalate: EscalateReason = "none"
        if analysis.source_mode is SourceMode.INTERACTION:
            return DirectGroundedResult(
                resolved_question=analysis.resolved_question,
                detected_language=analysis.detected_language,
                answer_language=analysis.answer_language,
                source_mode=analysis.source_mode,
                goals=analysis.goals,
                parts=(),
                proposed_status=AnswerStatus.INTERACTION,
                escalate_reason="none",
            )
        if len(analysis.parts) >= 2:
            escalate = "multipart_planning"
        elif any(c.kind is ConstraintKind.HYPOTHESIS for c in analysis.constraints) or any(
            c.usage_role is ConstraintUsageRole.FACT_TO_VERIFY for c in analysis.constraints
        ):
            escalate = "b1_structure"
        elif "calculate" in analysis.goals or re.search(
            r"\b(?:calculate|compute|derive|times|multipl)\b", question, re.I
        ):
            escalate = "calculation"
        elif not self._labels(prompt):
            escalate = "insufficient_evidence"

        if escalate != "none":
            return DirectGroundedResult(
                resolved_question=analysis.resolved_question,
                detected_language=analysis.detected_language,
                answer_language=analysis.answer_language,
                source_mode=analysis.source_mode,
                goals=analysis.goals,
                parts=analysis.parts,
                entities=analysis.entities,
                constraints=analysis.constraints,
                ambiguities=analysis.ambiguities,
                clarification_question=analysis.clarification_question,
                risk_tags=analysis.risk_tags,
                topic_action=analysis.topic_action,
                assessment_parts=(),
                proposed_status=AnswerStatus.ABSTAINED,
                unanswered_part_ids=tuple(p.part_id for p in analysis.parts),
                escalate_reason=escalate,
            )

        assessment = self._assessment(prompt)
        answer = self._answer(prompt)
        return DirectGroundedResult(
            resolved_question=analysis.resolved_question,
            detected_language=analysis.detected_language,
            answer_language=analysis.answer_language,
            source_mode=analysis.source_mode,
            goals=analysis.goals,
            parts=analysis.parts,
            entities=analysis.entities,
            constraints=analysis.constraints,
            ambiguities=analysis.ambiguities,
            clarification_question=(
                answer.clarification_question or analysis.clarification_question
            ),
            risk_tags=analysis.risk_tags,
            topic_action=analysis.topic_action,
            assessment_parts=assessment.parts,
            need_recovery=assessment.need_recovery,
            recovery_queries=assessment.recovery_queries,
            proposed_status=answer.proposed_status,
            claims=answer.claims,
            unanswered_part_ids=answer.unanswered_part_ids,
            conflicting_evidence_ids=answer.conflicting_evidence_ids,
            answer_structure=answer.answer_structure,
            escalate_reason="none",
        )

    def _assessment(self, prompt: str) -> EvidenceAssessment:
        """Mark available labels as supporting each mentioned part."""
        labels = self._labels(prompt)
        part_ids = re.findall(r'"part_id"\s*:\s*"([^"]+)"', prompt)
        if not part_ids:
            part_ids = ["p1"]
        part_ids = list(dict.fromkeys(part_ids))
        if not labels:
            return EvidenceAssessment(
                parts=tuple(
                    PartAssessment(
                        part_id=part_id,
                        support=EvidenceSupport.IRRELEVANT,
                        need_recovery=True,
                    )
                    for part_id in part_ids
                ),
                need_recovery=True,
                recovery_queries=("Team annual payment",)[:2],
            )
        per = max(1, len(labels) // max(1, len(part_ids)))
        parts: list[PartAssessment] = []
        for index, part_id in enumerate(part_ids):
            start = index * per
            chosen = labels[start : start + per] or labels[:1]
            parts.append(
                PartAssessment(
                    part_id=part_id,
                    support=EvidenceSupport.SUPPORTS,
                    selected_evidence_ids=tuple(chosen),
                    need_recovery=False,
                )
            )
        return EvidenceAssessment(parts=tuple(parts), need_recovery=False)

    def _evidence_section(self, prompt: str) -> str:
        """Return the evidence/candidate section used for grounded literals."""
        for marker in ("Evidence labels:", "Candidates:"):
            if marker in prompt:
                return prompt.split(marker, 1)[1]
        return prompt

    def _excerpt_numbers(self, prompt: str) -> list[str]:
        """Collect numeric literals from excerpts only (ignore UUID/id fields)."""
        numbers: list[str] = []
        for line in self._evidence_section(prompt).splitlines():
            excerpt = line.rsplit("|", 1)[-1] if "|" in line else line
            numbers.extend(_NUMBER.findall(excerpt))
        return numbers

    def _answer(self, prompt: str) -> StructuredAnswer:
        """Build a grounded single-claim answer citing available labels."""
        labels = self._labels(prompt)
        evidence_numbers = self._excerpt_numbers(prompt)
        sample_number = evidence_numbers[0] if evidence_numbers else None
        claim_text = (
            f"Documented annual payment is {sample_number} USD."
            if sample_number is not None and "USD" in prompt.upper()
            else (
                f"Supported value is {sample_number}."
                if sample_number is not None
                else "The documentation supports this statement."
            )
        )
        if "Issues:" in prompt and "Original answer:" in prompt:
            return StructuredAnswer(
                proposed_status=AnswerStatus.ANSWERED if labels else AnswerStatus.ABSTAINED,
                claims=(
                    (
                        AnswerClaim(
                            claim_id="c1",
                            part_id="p1",
                            text=claim_text,
                            evidence_refs=(labels[0],) if labels else (),
                            claim_type="numeric" if sample_number else "fact",
                            risk_tags=(("numeric_or_unit_sensitive",) if sample_number else ()),
                        ),
                    )
                    if labels
                    else ()
                ),
                unanswered_part_ids=() if labels else ("p1",),
            )

        part_ids = re.findall(r'"part_id"\s*:\s*"([^"]+)"', prompt)
        part_ids = [pid for pid in dict.fromkeys(part_ids) if pid.startswith("p")]
        if not part_ids:
            part_ids = ["p1"]
        if not labels:
            return StructuredAnswer(
                proposed_status=AnswerStatus.ABSTAINED,
                claims=(),
                unanswered_part_ids=tuple(part_ids),
            )

        claims: list[AnswerClaim] = []
        for index, part_id in enumerate(part_ids):
            ref = labels[min(index, len(labels) - 1)]
            text = claim_text if index == 0 else f"Documentation supports {part_id}."
            claims.append(
                AnswerClaim(
                    claim_id=f"c{index + 1}",
                    part_id=part_id,
                    text=text,
                    evidence_refs=(ref,),
                    claim_type="numeric" if index == 0 and sample_number else "fact",
                    risk_tags=(
                        ("numeric_or_unit_sensitive",) if index == 0 and sample_number else ()
                    ),
                )
            )
        return StructuredAnswer(
            proposed_status=AnswerStatus.ANSWERED,
            claims=tuple(claims),
            unanswered_part_ids=(),
        )

    def _verify(self, prompt: str) -> VerifierResult:
        """Return no semantic issues for deterministic fixtures."""
        del prompt
        return VerifierResult(issues=())

    def _summary(self, prompt: str) -> ConversationSummaryContent:
        """Build a typed summary from unsummarized user lines, retaining prior slots."""
        covered = 1
        if "Target covered_through_sequence:" in prompt:
            try:
                covered = int(
                    prompt.split("Target covered_through_sequence:", 1)[1].splitlines()[0].strip()
                )
            except ValueError:
                covered = 1

        entities: list[ProvenancedSlot] = []
        conditions: list[ProvenancedSlot] = []
        topics: list[ProvenancedSlot] = []
        if "Prior validated summary:" in prompt:
            prior_block = prompt.split("Prior validated summary:", 1)[1]
            if "Unsummarized user messages:" in prior_block:
                prior_block = prior_block.split("Unsummarized user messages:", 1)[0]
            for line in prior_block.splitlines():
                slot = _parse_prior_slot_line(line)
                if slot is None:
                    continue
                stripped = line.strip()
                if stripped.startswith("condition["):
                    conditions.append(slot)
                elif stripped.startswith("topic["):
                    topics.append(slot)
                else:
                    entities.append(slot)

        window = prompt
        if "Unsummarized user messages:" in prompt:
            window = prompt.split("Unsummarized user messages:", 1)[1]
            if "Target covered_through_sequence:" in window:
                window = window.split("Target covered_through_sequence:", 1)[0]

        for line in window.splitlines():
            if "message_id=" not in line or ":" not in line:
                continue
            match = re.search(r"message_id=([0-9a-fA-F-]{36})", line)
            if match is None:
                continue
            mid = UUID(match.group(1))
            content = line.split(":", 1)[1].strip()
            if not content:
                continue
            quote = content[: min(80, len(content))]
            polarity = SlotPolarity.ASSERTION
            if _CORRECTION.search(content):
                polarity = SlotPolarity.CORRECTION
            elif _NEGATION.search(content):
                polarity = SlotPolarity.NEGATION
            elif _HYPOTHESIS.search(content):
                polarity = SlotPolarity.HYPOTHESIS
            slot = ProvenancedSlot(
                message_id=mid,
                quote=quote,
                polarity=polarity,
                scope_key="topic" if not entities and not conditions and not topics else None,
                text=content[:200],
            )
            if _TOPIC_QUESTION.search(content) and polarity is SlotPolarity.ASSERTION:
                topics.append(
                    ProvenancedSlot(
                        message_id=mid,
                        quote=quote,
                        polarity=SlotPolarity.ASSERTION,
                        scope_key=f"topic:{mid}",
                        text=content[:120],
                    )
                )
            elif polarity is SlotPolarity.NEGATION or _NUMBER.search(content):
                conditions.append(slot)
            else:
                entities.append(slot)

        return ConversationSummaryContent(
            schema_version=SUMMARY_SCHEMA_VERSION,
            covered_through_sequence=max(1, covered),
            active_topic="conversation",
            user_entities=tuple(entities),
            user_conditions=tuple(conditions),
            discussed_topics=tuple(topics[:12]),
        )

    async def close(self) -> None:
        """Satisfy the provider lifecycle without owning resources."""
