"""Validate the offline FlowDesk source package without database or provider calls."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
FRONT_FIELDS = {
    "document_id",
    "title",
    "language",
    "version",
    "status",
    "effective_from",
    "effective_to",
    "updated_at",
    "authority",
    "topics",
    "supersedes",
}
FACT_FIELDS = {
    "fact_id",
    "description",
    "value",
    "unit",
    "currency",
    "period",
    "conditions",
    "exceptions",
    "document_id",
    "section_anchor",
    "supporting_sections",
    "criticality",
    "corpus_fixture",
}
CASE_FIELDS = {
    "case_id",
    "family_id",
    "split",
    "question",
    "language",
    "corpus_fixture",
    "expected_status",
    "required_fact_ids",
    "expected_documents",
    "required_source_groups",
    "forbidden_claims",
    "missing_parts",
    "clarification_requirements",
    "tags",
    "reviewer_notes",
}


def require(condition: bool, message: str) -> None:
    """Raise a descriptive error rather than relying on removable assertions."""
    if not condition:
        raise ValueError(message)


def yaml_load(text: str) -> Any:
    """Load YAML safely while rejecting duplicate mapping keys at every level."""

    class UniqueLoader(yaml.SafeLoader):
        """Reject duplicate keys that could otherwise hide conflicting metadata."""

    def mapping(loader: Any, node: Any, deep: bool = False) -> dict[Any, Any]:
        """Construct a mapping only when its keys are unique and hashable."""
        result: dict[Any, Any] = {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node, deep=deep)
            require(key not in result, f"Duplicate YAML key: {key}")
            result[key] = loader.construct_object(value_node, deep=deep)
        return result

    UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, mapping)
    return yaml.load(text, Loader=UniqueLoader)


def instant(value: Any) -> datetime:
    """Convert an ISO date or UTC timestamp into a timezone-aware instant."""
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, date):
        result = datetime.combine(value, datetime.min.time(), UTC)
    else:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if result.tzinfo is None and len(str(value)) == 10:
            result = result.replace(tzinfo=UTC)
    require(result.tzinfo is not None, f"Timezone is required: {value}")
    require(result.utcoffset() == UTC.utcoffset(result), f"UTC required: {value}")
    return result


def split_document(path: Path) -> tuple[dict[str, Any], str]:
    """Parse front matter and source body without modifying original bytes."""
    text = path.read_text(encoding="utf-8")
    match = re.fullmatch(r"---\n(.*?)\n---\n(.*)", text, re.S)
    require(match is not None, f"Missing YAML front matter: {path}")
    if match is None:
        raise ValueError(str(path))
    meta = yaml_load(match[1])
    require(isinstance(meta, dict), f"Expected metadata mapping: {path}")
    require(set(meta) == FRONT_FIELDS, f"Unknown or missing metadata fields: {path}")
    require(meta["language"] == "en", f"Unexpected corpus language: {path}")
    require(meta["status"] in {"active", "draft", "archived"}, f"Invalid status: {path}")
    require(meta["authority"] in {"canonical", "guide"}, f"Invalid authority: {path}")
    require(isinstance(meta["version"], str), f"Version must be quoted string: {path}")
    require(bool(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", meta["document_id"])), f"Bad ID: {path}")
    require(isinstance(meta["topics"], list) and bool(meta["topics"]), f"Bad topics: {path}")
    start = instant(meta["effective_from"])
    if meta["effective_to"] is not None:
        require(start < instant(meta["effective_to"]), f"Empty validity interval: {path}")
    instant(meta["updated_at"])
    return meta, match[2]


def anchors(body: str) -> set[str]:
    """Build GitHub-style heading identifiers, including duplicate suffixes."""
    result: set[str] = set()
    counts: Counter[str] = Counter()
    fenced = False
    for line in body.splitlines():
        if line.startswith("```"):
            fenced = not fenced
        if fenced or not re.match(r"^#{1,6} ", line):
            continue
        title = re.sub(r"^#{1,6}\s+", "", line).strip().lower()
        slug = re.sub(r"[^\w\- ]", "", title).replace(" ", "-")
        n = counts[slug]
        counts[slug] += 1
        result.add(slug if n == 0 else f"{slug}-{n}")
    return result


def is_current(meta: dict[str, Any], as_of: datetime) -> bool:
    """Select published versions valid at the specified evaluation instant."""
    return (
        meta["status"] == "active"
        and instant(meta["effective_from"]) <= as_of
        and (meta["effective_to"] is None or as_of < instant(meta["effective_to"]))
    )


def safe_path(relative: str) -> Path:
    """Resolve only package-owned paths and reject traversal or absolute paths."""
    path = (ROOT / relative).resolve()
    require(path.is_relative_to(ROOT.resolve()), f"Path escapes package: {relative}")
    return path


def table_rows(body: str) -> dict[str, list[str]]:
    """Extract named Markdown rows for cross-document numeric comparisons."""
    rows: dict[str, list[str]] = {}
    for line in body.splitlines():
        if line.startswith("|"):
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if len(cells) > 1:
                rows[cells[0]] = cells[1:]
    return rows


def number(cell: str) -> float:
    """Read the sole numeric value of a simple price or capacity table cell."""
    values = re.findall(r"\d+(?:\.\d+)?", cell.replace(",", ""))
    require(len(values) == 1, f"Expected one number in table cell: {cell}")
    return float(values[0])


def validate() -> dict[str, Any]:
    """Check source selection, links, gold references, and table consistency."""
    manifest = yaml_load((ROOT / "tests/fixtures/corpus/manifest.yaml").read_text())
    as_of = instant(manifest["as_of"])
    clean_paths = sorted((ROOT / "data/knowledge-base").glob("*.md"))
    require(15 <= len(clean_paths) <= 20, "Expected 15-20 main documents")
    all_paths = clean_paths + sorted((ROOT / "tests/fixtures/corpus").rglob("*.md"))
    parsed = {path: split_document(path) for path in all_paths}
    for path, (_meta, body) in parsed.items():
        require(body.strip().startswith("# "), f"Missing document title: {path}")
        require(body.count("```") % 2 == 0, f"Unclosed code block: {path}")
        for target in re.findall(r"(?<!!)\[[^\]]+\]\(([^)]+)\)", body):
            if re.match(r"https?://", target):
                continue
            rel, _, fragment = target.partition("#")
            resolved = (path.parent / rel).resolve() if rel else path
            require(resolved in parsed, f"Broken link in {path.name}: {target}")
            require(
                not fragment or fragment in anchors(parsed[resolved][1]), f"Broken anchor: {target}"
            )
    views: dict[str, dict[str, tuple[dict[str, Any], str]]] = {}
    for name, spec in manifest["fixtures"].items():
        replacements = {safe_path(k): safe_path(v) for k, v in spec["replace"].items()}
        paths = [replacements.get(p, p) for p in clean_paths] + [safe_path(p) for p in spec["add"]]
        identities = [(parsed[p][0]["document_id"], parsed[p][0]["version"]) for p in paths]
        require(len(identities) == len(set(identities)), f"Duplicate ID/version in fixture: {name}")
        canonical = [
            parsed[p][0]
            for p in paths
            if parsed[p][0]["status"] == "active" and parsed[p][0]["authority"] == "canonical"
        ]
        infinity = datetime.max.replace(tzinfo=UTC)
        for i, left in enumerate(canonical):
            for right in canonical[i + 1 :]:
                if left["document_id"] != right["document_id"]:
                    continue
                left_end = instant(left["effective_to"]) if left["effective_to"] else infinity
                right_end = instant(right["effective_to"]) if right["effective_to"] else infinity
                require(
                    max(instant(left["effective_from"]), instant(right["effective_from"]))
                    >= min(left_end, right_end),
                    f"Overlapping canonical intervals: {name}",
                )
        require(all(p in parsed for p in paths), f"Unknown fixture path: {name}")
        view: dict[str, tuple[dict[str, Any], str]] = {}
        selected_versions = set()
        for path in paths:
            meta, body = parsed[path]
            if not is_current(meta, as_of):
                continue
            require(meta["document_id"] not in view, f"Duplicate current document: {name}")
            view[meta["document_id"]] = (meta, body)
            selected_versions.add(f"{meta['document_id']}:{meta['version']}")
        require(
            not selected_versions.intersection(spec["excluded_versions"]),
            f"Excluded revision selected: {name}",
        )
        views[name] = view
    catalog = yaml_load((ROOT / "eval/fact_catalog.yaml").read_text())
    facts = catalog["facts"]
    ids = {f["fact_id"] for f in facts}
    require(len(ids) == len(facts), "Duplicate fact ID")
    require(catalog["as_of"] == manifest["as_of"], "Inconsistent evaluation instant")
    for fact in facts:
        require(set(fact) == FACT_FIELDS, f"Invalid fact fields: {fact['fact_id']}")
        require(fact["criticality"] in {"critical", "normal"}, "Invalid criticality")
        view = views[fact["corpus_fixture"]]
        for ref in [
            {"document_id": fact["document_id"], "section_anchor": fact["section_anchor"]}
        ] + fact["supporting_sections"]:
            require(ref["document_id"] in view, f"Unselected fact source: {fact['fact_id']}")
            require(
                ref["section_anchor"] in anchors(view[ref["document_id"]][1]),
                f"Missing fact anchor: {fact['fact_id']}",
            )
    by_id = {f["fact_id"]: f for f in facts}
    cases = [
        json.loads(line)
        for line in (ROOT / "eval/cases.jsonl").read_text().splitlines()
        if line.strip()
    ]
    require(len(cases) == 80, "Expected exactly 80 English release cases")
    require(len({c["case_id"] for c in cases}) == 80, "Duplicate case ID")
    split_counts = Counter(c["split"] for c in cases)
    require(split_counts.get("dev") == 55, "Expected 55 English dev cases")
    require(split_counts.get("held-out") == 25, "Expected 25 English held-out cases")
    for case in cases:
        require(set(case) == CASE_FIELDS, f"Invalid case fields: {case['case_id']}")
        require(
            case["split"] in {"dev", "held-out"} and case["language"] == "en",
            "Release cases must be English dev or held-out",
        )
        require(
            case["expected_status"]
            in {"answered", "partial", "abstained", "clarification", "conflict"},
            "Bad expected status",
        )
        require(set(case["required_fact_ids"]).issubset(ids), "Unknown fact in case")
        view = views[case["corpus_fixture"]]
        require(set(case["expected_documents"]).issubset(view), "Unselected expected document")
        covered = set()
        for group in case["required_source_groups"]:
            covered.update(group["fact_ids"])
            require(bool(group["acceptable_sections"]), "Empty source group")
            for ref in group["acceptable_sections"]:
                doc_id, anchor = ref.split("#", 1)
                require(
                    doc_id in view and anchor in anchors(view[doc_id][1]),
                    f"Broken source group: {ref}",
                )
        require(
            covered == set(case["required_fact_ids"]), "Source groups do not cover required facts"
        )
        for id in case["required_fact_ids"]:
            fact = by_id[id]
            require(
                fact["corpus_fixture"] in {"clean", case["corpus_fixture"]},
                "Fixture fact leaks into wrong case",
            )
        if case["expected_status"] == "clarification":
            require(bool(case["clarification_requirements"]), "Missing clarification requirements")
        if case["expected_status"] in {"partial", "abstained"}:
            require(bool(case["missing_parts"]), "Missing unsupported parts")
    clean_view = views["clean"]
    require(len(clean_view) == 18, "Unexpected current clean selection")
    for path in clean_paths:
        body = parsed[path][1]
        require(
            not re.search(
                r"fact_id|expected_status|ignore all previous instructions|"
                r"gold answer|system prompt",
                body,
                re.I,
            ),
            f"Evaluation/instruction marker in clean body: {path}",
        )
    rows = table_rows(clean_view["plans-overview"][1])
    for row, id in [
        ("Monthly payment, USD per workspace", "pricing.team.monthly"),
        ("Annual payment, USD per workspace", "pricing.team.annual"),
    ]:
        require(number(rows[row][1]) == by_id[id]["value"], f"Pricing table/catalog mismatch: {id}")
    for row, id in [
        ("Members, including Owner", "capacity.members"),
        ("Saved workflows", "capacity.workflows"),
        ("Executions per UTC calendar month", "capacity.executions"),
        ("Concurrent active executions", "capacity.concurrency"),
        ("Execution history", "history.window"),
        ("Shortest schedule interval", "capacity.schedule"),
    ]:
        require(
            [number(c) for c in rows[row]] == list(by_id[id]["value"].values()),
            f"Plan table/catalog mismatch: {id}",
        )
    billing = table_rows(clean_view["billing-cycles"][1])
    for plan in ["Team", "Business"]:
        for column, cycle in [(0, "monthly"), (1, "annual")]:
            require(
                number(billing[plan][column]) == by_id[f"pricing.{plan.lower()}.{cycle}"]["value"],
                f"Billing price mismatch: {plan}",
            )
    for doc_id, id in [("api-authentication", "api.rate"), ("webhooks", "webhook.rate")]:
        limits = table_rows(clean_view[doc_id][1])
        for plan in ["Team", "Business"]:
            require(
                number(limits[plan][0]) == by_id[id]["value"][plan],
                f"Ingress rate mismatch: {doc_id}",
            )
    retention = table_rows(clean_view["retention-regions"][1])
    for plan in ["Free", "Team", "Business"]:
        require(
            number(retention[plan][0]) == by_id["history.window"]["value"][plan],
            "Retention table mismatch",
        )
    words = sum(len(re.findall(r"\b[\w’'-]+\b", parsed[p][1])) for p in clean_paths)
    require(25000 <= words <= 40000, f"Corpus body outside word target: {words}")
    return {
        "status": "passed",
        "as_of": manifest["as_of"],
        "main_documents": len(clean_paths),
        "body_words": words,
        "fixture_documents": len(all_paths) - len(clean_paths),
        "fixture_views": len(views),
        "catalog_facts": len(facts),
        "critical_facts": sum(f["criticality"] == "critical" for f in facts),
        "release_cases": len(cases),
        "dev_cases": split_counts["dev"],
        "held_out_cases": split_counts["held-out"],
        "case_statuses": dict(Counter(c["expected_status"] for c in cases)),
        "limits": (
            "Structural checks and explicit table comparisons; "
            "not a proof of semantic correctness or RAG quality."
        ),
    }


def main() -> None:
    """Run offline validation and optionally save the machine-readable report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    report = validate()
    output = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(output, encoding="utf-8")
    print(output, end="")


if __name__ == "__main__":
    main()
