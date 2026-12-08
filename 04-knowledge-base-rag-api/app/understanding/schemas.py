"""Define the structured query-analysis contract used before retrieval."""

from enum import StrEnum
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.constants import MAX_QUERY_PARTS
from app.texts.understanding import (
    ANALYSIS_CONSTRAINT_INVALID,
    ANALYSIS_GOALS_INVALID,
    ANALYSIS_PARTS_INVALID,
    ANALYSIS_SEARCH_QUERIES_INVALID,
)

GoalLabel = Literal[
    "explain",
    "compare",
    "procedure",
    "troubleshoot",
    "summarize",
    "enumerate",
    "check_condition",
    "calculate",
    "other",
]

RiskTag = Literal[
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
]


class SourceMode(StrEnum):
    """Describe which evidence channels a turn may consult."""

    KNOWLEDGE = "knowledge"
    CONVERSATION = "conversation"
    MIXED = "mixed"
    INTERACTION = "interaction"


class ConstraintKind(StrEnum):
    """Preserve assertion polarity without inventing product facts."""

    ASSERTION = "assertion"
    NEGATION = "negation"
    HYPOTHESIS = "hypothesis"
    CORRECTION = "correction"


class ConstraintUsageRole(StrEnum):
    """Describe how a constraint is used in the question (not calculation trust)."""

    FACT_TO_VERIFY = "fact_to_verify"
    REQUESTED_RESULT = "requested_result"
    FILTER = "filter"
    USER_PARAMETER = "user_parameter"
    OTHER = "other"


class PartAnswerMode(StrEnum):
    """Describe how a knowledge part may be answered under B1."""

    DOCUMENTED_LOOKUP = "documented_lookup"
    VERIFY_PREMISE = "verify_premise"


class UnderstandingRecord(BaseModel):
    """Reject unknown analysis fields and prevent in-place mutation."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class EntityMention(UnderstandingRecord):
    """Retain an open typed entity with provenance into the user input."""

    name: str = Field(min_length=1)
    entity_type: str = Field(min_length=1)
    value: str = Field(min_length=1)
    provenance: str = Field(min_length=1)


class ConstraintMention(UnderstandingRecord):
    """Retain one user constraint with polarity, usage role, and provenance."""

    constraint_id: str = Field(min_length=1)
    kind: ConstraintKind
    usage_role: ConstraintUsageRole
    text: str = Field(min_length=1)
    provenance: str = Field(min_length=1)


class SearchQuery(UnderstandingRecord):
    """Bind one retrieval formulation to its language and part."""

    text: str = Field(min_length=1)
    language: str = Field(min_length=2)
    role: Literal["original", "english"] = "english"


class QueryPart(UnderstandingRecord):
    """Describe one independent retrieval part of the user question."""

    part_id: str = Field(min_length=1)
    text: str = Field(min_length=1)
    answer_mode: PartAnswerMode
    search_queries: tuple[SearchQuery, ...] = Field(min_length=1, max_length=2)
    scoped_constraint_ids: tuple[str, ...] = ()


class QueryAnalysis(UnderstandingRecord):
    """Expose the validated structured plan produced before retrieval."""

    resolved_question: str = Field(min_length=1)
    detected_language: str = Field(min_length=2)
    answer_language: str = Field(min_length=2)
    retrieval_language: Literal["en"] = "en"
    source_mode: SourceMode
    goals: tuple[GoalLabel, ...] = Field(max_length=3)
    parts: tuple[QueryPart, ...] = Field(max_length=MAX_QUERY_PARTS)
    entities: tuple[EntityMention, ...] = ()
    constraints: tuple[ConstraintMention, ...] = ()
    used_message_ids: tuple[UUID, ...] = ()
    ambiguities: tuple[str, ...] = ()
    clarification_question: str | None = None
    risk_tags: tuple[RiskTag, ...] = ()
    topic_action: Literal["continue", "switch", "clarify"] = "continue"
    referent_resolution: Literal["none", "resolved", "ambiguous"] = "none"
    referent_candidates: tuple[str, ...] = ()
    reasoning_effort: Literal["none", "low", "medium"] = "none"

    @field_validator("goals")
    @classmethod
    def unique_goals(cls, value: tuple[GoalLabel, ...]) -> tuple[GoalLabel, ...]:
        """Reject duplicate goal labels."""
        if len(set(value)) != len(value):
            raise ValueError(ANALYSIS_GOALS_INVALID)
        return value

    @model_validator(mode="after")
    def bounded_parts_and_queries(self) -> Self:
        """Enforce part and search-query limits from the specification."""
        if len(self.parts) > MAX_QUERY_PARTS:
            raise ValueError(ANALYSIS_PARTS_INVALID)
        part_ids = [part.part_id for part in self.parts]
        if len(part_ids) != len(set(part_ids)):
            raise ValueError(ANALYSIS_PARTS_INVALID)
        for part in self.parts:
            if not part.search_queries:
                raise ValueError(ANALYSIS_SEARCH_QUERIES_INVALID)
            if len(part.search_queries) > 2:
                raise ValueError(ANALYSIS_SEARCH_QUERIES_INVALID)
        if any(
            constraint.kind is ConstraintKind.HYPOTHESIS
            and "assert" in constraint.provenance.lower()
            for constraint in self.constraints
        ):
            raise ValueError(ANALYSIS_CONSTRAINT_INVALID)
        if self.topic_action == "clarify" and not self.clarification_question:
            raise ValueError(ANALYSIS_CONSTRAINT_INVALID)
        return self
