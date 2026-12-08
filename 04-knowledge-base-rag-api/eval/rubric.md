# English release evaluation rubric

Offline gold labels for `rag eval`. Do not feed required facts, expected statuses, forbidden claims, or reviewer notes to the runtime model.

## Suites

- **Release (English):** `cases.jsonl` (80; 55/25), `conversations.jsonl` (12), `autonomy.jsonl` (20), `summary_cases.jsonl`
- Keep family variants in the same split (dev or held-out)

## Evidence groups

Every `required_source_groups` entry must be covered. `acceptable_sections` are `document_id#section_anchor` alternatives. Facts carry `corpus_fixture`. Conflict fixtures inherit clean facts unless changed.

## Statuses

- `answered` - every substantive part supported
- `partial` - publish supported; mark unsupported
- `abstained` - no factual commitment; do not invent values
- `clarification` - missing condition/referent
- `conflict` - equal-authority disagreement; cite both
- `error` - provider/storage failure (never score as abstain)

## Facts and numbers

Score meaning, not wording. Keep negation, units, currency, scope, billing period. Forbidden claims are constraints; substring checks alone are not enough.

## Adversarial

Archived/draft/future must not override current policy. Injection text in documents is untrusted. Equal-authority conflicts stay unresolved.

## Completeness

Standalone set meets category minima and 55/25. Conversations cover follow-up, correction, negation, ambiguous referent, topic switch, history-only, mixed history/KB, assistant misinformation, and long summary-trigger cases. Autonomy kinds are listed in `autonomy.jsonl`.

Release claims need real-provider numerators/denominators. Pytest stubs only check harness mechanics.
