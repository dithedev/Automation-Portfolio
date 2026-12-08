"""Score candidate evidence group coverage for retrieval evaluation."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from app.retrieval.models import HydratedChunk, RetrievalTrace


@dataclass(frozen=True, slots=True)
class SourceGroup:
    """Describe one required evidence group for a case."""

    fact_ids: tuple[str, ...]
    acceptable_sections: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class EvalCase:
    """Retain one held-out or development retrieval evaluation case."""

    case_id: str
    split: str
    question: str
    language: str
    required_source_groups: tuple[SourceGroup, ...]
    tags: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CaseCoverage:
    """Report whether every required source group was hit in the fused set."""

    case_id: str
    covered_groups: int
    total_groups: int
    missing_sections: tuple[str, ...]
    hit_sections: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CoverageReport:
    """Aggregate coverage@K across an evaluation split."""

    split: str
    profile: str
    covered_cases: int
    total_cases: int
    covered_groups: int
    total_groups: int
    cases: tuple[CaseCoverage, ...]

    @property
    def case_coverage(self) -> float:
        """Return the fraction of cases with every required group covered."""
        if self.total_cases == 0:
            return 1.0
        return self.covered_cases / self.total_cases

    @property
    def group_coverage(self) -> float:
        """Return the fraction of required source groups covered."""
        if self.total_groups == 0:
            return 1.0
        return self.covered_groups / self.total_groups


def load_cases(path: Path, *, split: str | None = "dev") -> tuple[EvalCase, ...]:
    """Load JSONL evaluation cases, optionally filtered by split."""
    cases: list[EvalCase] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        raw: dict[str, Any] = json.loads(line)
        if split is not None and raw.get("split") != split:
            continue
        groups = tuple(
            SourceGroup(
                fact_ids=tuple(group.get("fact_ids") or ()),
                acceptable_sections=tuple(group.get("acceptable_sections") or ()),
            )
            for group in raw.get("required_source_groups") or ()
        )
        cases.append(
            EvalCase(
                case_id=str(raw["case_id"]),
                split=str(raw["split"]),
                question=str(raw["question"]),
                language=str(raw.get("language") or "en"),
                required_source_groups=groups,
                tags=tuple(raw.get("tags") or ()),
            )
        )
    return tuple(cases)


def load_profiles(path: Path) -> dict[str, dict[str, Any]]:
    """Load named retrieval evaluation profiles from YAML."""
    payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    profiles = payload.get("profiles") or {}
    return {str(name): dict(config) for name, config in profiles.items()}


def section_labels(items: Sequence[HydratedChunk]) -> set[str]:
    """Build document#anchor labels matching evaluation acceptable_sections."""
    labels: set[str] = set()
    for item in items:
        labels.add(f"{item.hit.document_id}#{item.hit.section_anchor}")
    return labels


def score_case(
    case: EvalCase,
    trace: RetrievalTrace,
    *,
    metric: str = "coverage",
    oracle_sections: Sequence[str] | None = None,
) -> CaseCoverage:
    """Mark a source group covered when any acceptable section appears in candidates."""
    fused_labels = {f"{hit.document_id}#{hit.section_anchor}" for hit in trace.fused_hits[:20]}
    packed_labels = section_labels(trace.packed.items)
    if metric == "packed":
        observed = packed_labels
    elif metric == "oracle":
        observed = set(oracle_sections or ()) | packed_labels
    else:
        observed = fused_labels | packed_labels

    missing: list[str] = []
    covered = 0
    for group in case.required_source_groups:
        if any(section in observed for section in group.acceptable_sections):
            covered += 1
        else:
            missing.extend(group.acceptable_sections)

    return CaseCoverage(
        case_id=case.case_id,
        covered_groups=covered,
        total_groups=len(case.required_source_groups),
        missing_sections=tuple(dict.fromkeys(missing)),
        hit_sections=tuple(sorted(observed)),
    )


def multi_source_cases(cases: Sequence[EvalCase]) -> tuple[EvalCase, ...]:
    """Select cases that require multiple source groups or carry the multi-source tag."""
    selected: list[EvalCase] = []
    for case in cases:
        if "multi-source" in case.tags or "multi_source" in case.tags:
            selected.append(case)
            continue
        if len(case.required_source_groups) >= 2:
            selected.append(case)
    return tuple(selected)


def oracle_sections_for_case(case: EvalCase) -> tuple[str, ...]:
    """Expose ideal evidence sections to isolate retrieval from later generation."""
    sections: list[str] = []
    for group in case.required_source_groups:
        sections.extend(group.acceptable_sections)
    return tuple(dict.fromkeys(sections))


def aggregate_coverage(
    results: Sequence[CaseCoverage],
    *,
    split: str,
    profile: str,
) -> CoverageReport:
    """Aggregate per-case coverage into gate numerator and denominator counts."""
    covered_cases = sum(
        1
        for result in results
        if result.total_groups and result.covered_groups == result.total_groups
    )
    covered_groups = sum(result.covered_groups for result in results)
    total_groups = sum(result.total_groups for result in results)
    return CoverageReport(
        split=split,
        profile=profile,
        covered_cases=covered_cases,
        total_cases=len(results),
        covered_groups=covered_groups,
        total_groups=total_groups,
        cases=tuple(results),
    )
