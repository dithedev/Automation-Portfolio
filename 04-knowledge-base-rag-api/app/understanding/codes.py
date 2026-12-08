"""Typed machine codes for query-analysis and B1 publication gates."""

from enum import StrEnum


class AnalysisStructureCode(StrEnum):
    """Stable machine codes for Gate 1 structural validation failures."""

    CONSTRAINT_ID_INVALID = "analysis_structure_constraint_id_invalid"
    DANGLING_CONSTRAINT_REF = "analysis_structure_dangling_constraint_ref"
    HYPOTHESIS_ROLE_INVALID = "analysis_structure_hypothesis_role_invalid"
    FACT_TO_VERIFY_UNSCOPED = "analysis_structure_fact_to_verify_unscoped"
    VERIFY_PREMISE_SCOPE_INVALID = "analysis_structure_verify_premise_scope_invalid"
    REQUESTED_RESULT_MISSING = "analysis_structure_requested_result_missing"
    REQUESTED_RESULT_SCOPE_INVALID = "analysis_structure_requested_result_scope_invalid"
    DOCUMENTED_LOOKUP_MISSING = "analysis_structure_documented_lookup_missing"
    DOCUMENTED_LOOKUP_SCOPE_INVALID = "analysis_structure_documented_lookup_scope_invalid"
    B1_STRUCTURE_INCOMPLETE = "analysis_structure_b1_incomplete"
    EMPTY_PARTS_INVALID = "analysis_structure_empty_parts_invalid"
    SUMMARIZE_PARTS_NOT_ATOMIC = "analysis_structure_summarize_parts_not_atomic"
    COMPARE_PARTS_NOT_ATOMIC = "analysis_structure_compare_parts_not_atomic"
    SUMMARIZE_PARTS_MODE_MIX_REQUIRED = "analysis_structure_summarize_parts_mode_mix_required"


class PublicationDenialCode(StrEnum):
    """Stable machine codes for Gate 2 part-level publication denials."""

    NOT_SUPPORTED = "publication_not_supported"
    NO_SELECTED_EVIDENCE = "publication_no_selected_evidence"
    CALCULATION_NOT_ALLOWED = "publication_calculation_not_allowed"
