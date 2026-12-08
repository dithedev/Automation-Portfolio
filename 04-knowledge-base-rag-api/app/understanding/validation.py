"""Validate query-analysis inputs and outputs without domain keyword routing."""

from __future__ import annotations

import re

from app.indexing.errors import IndexValidationError
from app.texts.understanding import (
    ANALYSIS_INPUT_EMPTY,
    ANALYSIS_OUTPUT_INVALID,
    ANALYSIS_PROTECTED_VALUE_LOST,
)
from app.understanding.codes import AnalysisStructureCode
from app.understanding.schemas import (
    ConstraintKind,
    ConstraintMention,
    ConstraintUsageRole,
    PartAnswerMode,
    QueryAnalysis,
    QueryPart,
    SourceMode,
)

_NUMBER = re.compile(r"\b\d+(?:[.,]\d+)?\b")
_IDENTIFIER = re.compile(r"\b[A-Z]{2,}-?\d{2,}\b")
_NEGATION = re.compile(
    r"\b(?:not|never|no|without|except|excluding|cannot|can't|won't)\b",
    re.IGNORECASE,
)


def validate_analysis_input(question: str) -> str:
    """Reject blank questions before any provider call."""
    text = question.strip()
    if not text:
        raise IndexValidationError(ANALYSIS_INPUT_EMPTY)
    return text


def is_b1_active(analysis: QueryAnalysis) -> bool:
    """Return True when a user-side hypothesis activates B1 publication policy.

    Model-assigned ``usage_role=fact_to_verify`` without ``kind=hypothesis`` is
    inert and must not enable the strict B1 structure gate.
    """
    return any(
        constraint.kind is ConstraintKind.HYPOTHESIS for constraint in analysis.constraints
    )


def normalize_inert_b1_roles(analysis: QueryAnalysis) -> QueryAnalysis:
    """Demote inert fact_to_verify roles when no user hypothesis exists.

    Ordinary corpus lookups (including unknown/unpublished facts) must not become
    hard technical errors because the model tagged a constraint as fact_to_verify
    without a hypothesis. Demote those roles to ``other`` before structure gates.
    """
    if any(constraint.kind is ConstraintKind.HYPOTHESIS for constraint in analysis.constraints):
        return analysis
    changed = False
    normalized: list[ConstraintMention] = []
    for constraint in analysis.constraints:
        if constraint.usage_role is ConstraintUsageRole.FACT_TO_VERIFY:
            normalized.append(
                constraint.model_copy(update={"usage_role": ConstraintUsageRole.OTHER})
            )
            changed = True
        else:
            normalized.append(constraint)
    if not changed:
        return analysis
    return analysis.model_copy(update={"constraints": tuple(normalized)})


def _parts_scoping(
    analysis: QueryAnalysis,
    constraint_id: str,
) -> list[QueryPart]:
    """Return parts that list the constraint id in scoped_constraint_ids."""
    return [part for part in analysis.parts if constraint_id in part.scoped_constraint_ids]


def collect_b1_structure_violations(analysis: QueryAnalysis) -> tuple[str, ...]:
    """Return every B1 structure violation code without short-circuiting.

    Collecting the full set lets a single contract retry address all failures
    instead of oscillating between first-raised codes across attempts.
    """
    if analysis.source_mode is SourceMode.INTERACTION or not analysis.parts:
        return ()
    if not is_b1_active(analysis):
        return ()

    codes: list[str] = []
    by_id = {constraint.constraint_id: constraint for constraint in analysis.constraints}
    fact_ids = [
        constraint.constraint_id
        for constraint in analysis.constraints
        if constraint.usage_role is ConstraintUsageRole.FACT_TO_VERIFY
    ]
    result_ids = [
        constraint.constraint_id
        for constraint in analysis.constraints
        if constraint.usage_role is ConstraintUsageRole.REQUESTED_RESULT
    ]
    if not fact_ids:
        codes.append(AnalysisStructureCode.B1_STRUCTURE_INCOMPLETE.value)
    if not result_ids:
        codes.append(AnalysisStructureCode.REQUESTED_RESULT_MISSING.value)

    documented = [
        part for part in analysis.parts if part.answer_mode is PartAnswerMode.DOCUMENTED_LOOKUP
    ]
    if not documented:
        codes.append(AnalysisStructureCode.DOCUMENTED_LOOKUP_MISSING.value)

    for fact_id in fact_ids:
        verify_parts = [
            part
            for part in _parts_scoping(analysis, fact_id)
            if part.answer_mode is PartAnswerMode.VERIFY_PREMISE
        ]
        if not verify_parts:
            codes.append(AnalysisStructureCode.FACT_TO_VERIFY_UNSCOPED.value)

    for part in analysis.parts:
        if part.answer_mode is PartAnswerMode.VERIFY_PREMISE:
            scoped = [by_id[cid] for cid in part.scoped_constraint_ids if cid in by_id]
            if not any(item.usage_role is ConstraintUsageRole.FACT_TO_VERIFY for item in scoped):
                codes.append(AnalysisStructureCode.VERIFY_PREMISE_SCOPE_INVALID.value)
            if any(item.usage_role is ConstraintUsageRole.REQUESTED_RESULT for item in scoped):
                codes.append(AnalysisStructureCode.VERIFY_PREMISE_SCOPE_INVALID.value)

        if part.answer_mode is PartAnswerMode.DOCUMENTED_LOOKUP and part.scoped_constraint_ids:
            scoped = [by_id[cid] for cid in part.scoped_constraint_ids if cid in by_id]
            if not any(item.usage_role is ConstraintUsageRole.REQUESTED_RESULT for item in scoped):
                codes.append(AnalysisStructureCode.DOCUMENTED_LOOKUP_SCOPE_INVALID.value)
            if any(
                item.usage_role is ConstraintUsageRole.FACT_TO_VERIFY
                or item.kind is ConstraintKind.HYPOTHESIS
                for item in scoped
            ):
                codes.append(AnalysisStructureCode.DOCUMENTED_LOOKUP_SCOPE_INVALID.value)

    for result_id in result_ids:
        lookup_parts = [
            part
            for part in _parts_scoping(analysis, result_id)
            if part.answer_mode is PartAnswerMode.DOCUMENTED_LOOKUP
        ]
        if not lookup_parts:
            codes.append(AnalysisStructureCode.REQUESTED_RESULT_SCOPE_INVALID.value)
        for part in _parts_scoping(analysis, result_id):
            if part.answer_mode is PartAnswerMode.VERIFY_PREMISE:
                codes.append(AnalysisStructureCode.REQUESTED_RESULT_SCOPE_INVALID.value)

    if not any(
        part.answer_mode is PartAnswerMode.DOCUMENTED_LOOKUP
        and any(
            by_id[cid].usage_role is ConstraintUsageRole.REQUESTED_RESULT
            for cid in part.scoped_constraint_ids
            if cid in by_id
        )
        for part in analysis.parts
    ):
        codes.append(AnalysisStructureCode.DOCUMENTED_LOOKUP_MISSING.value)

    return tuple(dict.fromkeys(codes))


def _validate_b1_structure(analysis: QueryAnalysis) -> None:
    """Enforce B1 typed structure when a user hypothesis is present."""
    violations = collect_b1_structure_violations(analysis)
    if violations:
        raise IndexValidationError(violations[0])


def _validate_structure(analysis: QueryAnalysis) -> None:
    """Run Gate 1 structural checks without lexical part.text heuristics."""
    ids: list[str] = []
    for constraint in analysis.constraints:
        cid = constraint.constraint_id.strip()
        if not cid or cid != constraint.constraint_id:
            raise IndexValidationError(AnalysisStructureCode.CONSTRAINT_ID_INVALID.value)
        ids.append(cid)
        if constraint.kind is ConstraintKind.HYPOTHESIS:
            if constraint.usage_role is not ConstraintUsageRole.FACT_TO_VERIFY:
                raise IndexValidationError(AnalysisStructureCode.HYPOTHESIS_ROLE_INVALID.value)
    if len(ids) != len(set(ids)):
        raise IndexValidationError(AnalysisStructureCode.CONSTRAINT_ID_INVALID.value)

    known = set(ids)
    for part in analysis.parts:
        for cid in part.scoped_constraint_ids:
            if cid not in known:
                raise IndexValidationError(AnalysisStructureCode.DANGLING_CONSTRAINT_REF.value)

    _validate_summarize_atomic_parts(analysis)
    _validate_summarize_mode_mix(analysis)
    _validate_compare_atomic_parts(analysis)
    if is_b1_active(analysis):
        _validate_b1_structure(analysis)


def _validate_summarize_atomic_parts(analysis: QueryAnalysis) -> None:
    """Require mixed summarize/enumerate asks to split conversation vs knowledge parts.

    Domain-agnostic: when the turn is mixed and the goal is summarize/enumerate,
    a single part cannot honestly cover both recall and documented lookup. Prefer
    clarification over silent bundling when the model emits only one part.
    """
    if analysis.topic_action == "clarify":
        return
    if analysis.source_mode is not SourceMode.MIXED:
        return
    if not any(goal in {"summarize", "enumerate"} for goal in analysis.goals):
        return
    if len(analysis.parts) < 2:
        raise IndexValidationError(AnalysisStructureCode.SUMMARIZE_PARTS_NOT_ATOMIC.value)


def _validate_summarize_mode_mix(analysis: QueryAnalysis) -> None:
    """Require mixed summarize/enumerate to use both answer modes.

    Typed contract: conversation recalls must use verify_premise; corpus facts use
    documented_lookup. All-documented_lookup mixed summarizes lose conversation
    candidacy under B1 and starve knowledge slots during assessment.
    """
    if analysis.topic_action == "clarify":
        return
    if analysis.source_mode is not SourceMode.MIXED:
        return
    if not any(goal in {"summarize", "enumerate"} for goal in analysis.goals):
        return
    if len(analysis.parts) < 2:
        return
    modes = {part.answer_mode for part in analysis.parts}
    if PartAnswerMode.VERIFY_PREMISE not in modes or PartAnswerMode.DOCUMENTED_LOOKUP not in modes:
        raise IndexValidationError(AnalysisStructureCode.SUMMARIZE_PARTS_MODE_MIX_REQUIRED.value)


def _validate_compare_atomic_parts(analysis: QueryAnalysis) -> None:
    """Require compare goals to emit at least two independent QueryPart slots.

    Typed contract only: uses ``goals`` and ``parts`` length. Does not inspect
    free-text part bodies, numerals, or entity names. A single bundled part cannot
    expose a missing compare side to coverage later.
    """
    if analysis.topic_action == "clarify":
        return
    if analysis.source_mode is SourceMode.INTERACTION:
        return
    if "compare" not in analysis.goals:
        return
    if len(analysis.parts) < 2:
        raise IndexValidationError(AnalysisStructureCode.COMPARE_PARTS_NOT_ATOMIC.value)


def validate_analysis_output(
    analysis: QueryAnalysis,
    *,
    original_question: str,
) -> QueryAnalysis:
    """Require protected values, negation polarity, and B1 structural integrity."""
    source = original_question
    numbers = set(_NUMBER.findall(source))
    identifiers = set(_IDENTIFIER.findall(source))
    has_negation = bool(_NEGATION.search(source))

    retained = " ".join(
        [
            analysis.resolved_question,
            *(part.text for part in analysis.parts),
            *(constraint.text for constraint in analysis.constraints),
            *(query.text for part in analysis.parts for query in part.search_queries),
        ]
    )

    for number in numbers:
        if number not in retained and number.replace(",", "") not in retained:
            raise IndexValidationError(ANALYSIS_PROTECTED_VALUE_LOST)

    for identifier in identifiers:
        if identifier not in retained:
            raise IndexValidationError(ANALYSIS_PROTECTED_VALUE_LOST)

    if has_negation and not any(
        constraint.kind is ConstraintKind.NEGATION for constraint in analysis.constraints
    ):
        if not _NEGATION.search(retained):
            raise IndexValidationError(ANALYSIS_PROTECTED_VALUE_LOST)

    if analysis.source_mode.value == "interaction" and analysis.parts:
        raise IndexValidationError(ANALYSIS_OUTPUT_INVALID)

    if (
        analysis.source_mode is not SourceMode.INTERACTION
        and analysis.topic_action != "clarify"
        and not analysis.parts
    ):
        raise IndexValidationError(AnalysisStructureCode.EMPTY_PARTS_INVALID.value)

    analysis = normalize_inert_b1_roles(analysis)
    _validate_structure(analysis)
    return analysis
