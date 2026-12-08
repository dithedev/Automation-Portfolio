# Technical reference

Operator-oriented deep dive (configuration, decisions, full CLI gates). Portfolio overview: [README.md](../README.md).

---

# Knowledge Base RAG API

Evidence-grounded RAG API over a **versioned** synthetic SaaS knowledge base. English is the evaluated language; other languages are best effort.

The demo corpus and UI brand are **FlowDesk** (team automation: Gmail, Slack, HubSpot, API, webhooks). Plan names and prices in fixtures are synthetic demo data - not special-cased in the ask path.

License: [LICENSE](LICENSE). Offline eval rubric: [eval/rubric.md](eval/rubric.md).

## What it does

- Ingests Markdown into PostgreSQL + Qdrant as a **generation-bound** index (fingerprint → build or no-op → publish via alias).
- Answers `POST /v1/ask` with structured claims, citations, coverage, and typed statuses (`answered`, `partial`, `abstained`, `clarification`, `conflict`, `interaction`, `error`).
- Optional session memory for follow-ups (opaque token + revision-checked turns). Typed summary retains USER-provenanced facts and bounded discussed topics; KB facts are always re-retrieved. Assistant memory is never knowledge-base truth. Standalone asks ignore prior turns.
- Operator CLI (`rag`) for ingest, index lifecycle, retrieve, ask, sessions maintenance, and evaluation suites.

## Technical decisions

The product rule is: do not invent policy. Anything published must rest on allowlisted evidence from the **active index generation**, or on USER conversation text the client already sent. That single constraint drives the stack.

**Generation-bound index.** Ingest fingerprints corpus content together with prompts and models, then builds, reuses (`no_op`), or reactivates a generation. Children live in a generation-scoped Qdrant collection; Postgres records documents/chunks and which generation is active. Publish flips the `kb_active` alias. `/ready` requires schema revision, active generation, and alias target to agree - so answers cannot silently ride a stale or mismatched collection. Edit Markdown → re-ingest.

**Retrieve-first Direct Grounded, escalate to FULL.** Default ask (`DIRECT_GROUNDED_ROUTE=on`) packs hybrid evidence and runs one structured Direct Grounded LLM call (analysis + disposition + claims). Deterministic validators run after the model. Risk paths may verify and repair once. If DG cannot finish honestly, it escalates with a typed reason into FULL (analyze → retrieve-by-parts → assess → answer). `DIRECT_GROUNDED_ROUTE=off` forces FULL-only for operators. HTTP and CLI share `app/services/ask_pipeline.py`.

**Hybrid retrieval with a hard pack budget.** Dense + BM25 sparse search fuse with RRF, then packing respects `EVIDENCE_TOKEN_BUDGET`. Related-only hits do not cover a query part. Query embeddings use an LRU plus Postgres cache.

**Post-model gates, not prompt hope.** Citations, numeric literals, conflicts, coverage/status, and typed absence are enforced in code. Pack omission is not “unpublished”; documented absence needs `claim_type=absence` with `ABSENCE_ATTESTED` support alignment - not a lexical phrase dictionary. Conflict and false-premise/hypothesis paths stay fail-closed. User text and retrieved corpus are untrusted.

**Assistant memory ≠ knowledge base.** Sessions use an opaque token and a revision for ordering/idempotency. Summaries keep USER-provenanced facts and a bounded topic list; KB policy is always re-retrieved. Conversation claims may cite USER history labels (`H*`) only. Standalone asks ignore history.

**Real provider, local seatbelts.** No Fake LLM. Process-local spend caps (`DEMO_SPEND_CAP_USD` / `MONTHLY_SPEND_CAP_USD` via `app/cost/`), ask wall-clock deadline, and a small concurrency gate protect demos. Caps and the gate are not distributed across hosts.

## Architecture (Direct Grounded)

Default ask routing (`DIRECT_GROUNDED_ROUTE=on` in [`.env.example`](.env.example)):

```mermaid
flowchart TD
  ask[Ask] --> retrieve[Retrieve_and_pack]
  retrieve --> dg[DirectGrounded_LLM]
  dg --> validators[Deterministic_validators]
  validators --> risk{Risk_path?}
  risk -->|yes| verify[Verify_plus_one_repair]
  risk -->|no| publish[Publish]
  verify --> publish
  validators --> escalate{Typed_escalate?}
  escalate -->|yes| full[FULL_pipeline]
  escalate -->|no| publish
  full --> publish
```

1. **Retrieve-first Direct Grounded** - one structured LLM call over a packed evidence pack.
2. **Deterministic validators** - citations, numbers, conflicts, typed absence, evidence-kind / USER-history H-citations, coverage/status.
3. **Optional verify + one repair** for answered/partial risk paths.
4. **FULL fallback** on typed escalate - never loops on empty parts.

| `DIRECT_GROUNDED_ROUTE` | Behavior |
|---|---|
| `on` (production default) | Direct Grounded first; escalate to FULL on typed reasons |
| `off` | FULL-only: analyze → retrieve-by-parts → assess → answer → validate/verify/repair |

Typed escalate reasons (`app/services/direct_grounded.py`): `prefer_full`, `insufficient_evidence`, `multipart_planning`, `b1_structure`, `conflict_unresolved`, `calculation`, `ambiguity`, `memory_referent`.

CLI / trace markers: `direct_grounded`, `direct_grounded_fallback:<reason>`. Latency stages: `retrieval`, `direct_grounded`, `analysis`, `assessment`, `answer`, `verification`, `repair` (+ session `summary`). Successful DG skips unused FULL LLM stages.

## Safety and grounding

- Claims require allowlisted evidence; `related_only` labels do not cover a part.
- Numeric literals in claim text must appear in cited excerpts (or pass validated derivation rules).
- Pack omission is not “absence”. Documented absence needs typed `claim_type=absence` with `ABSENCE_ATTESTED` support.
- Conversation claims cite **USER** history labels (`H*`) only; assistant text is never KB truth.
- Conflict, false-premise / hypothesis, and session isolation gates stay fail-closed.
- User questions and corpus text are untrusted (prompt-injection fixtures + `tests/security/`).

## Requirements / stack

| Layer | Choice |
|---|---|
| Python | 3.13 (`>=3.13,<3.14`) |
| Package manager | [uv](https://github.com/astral-sh/uv) + lockfile `uv.lock` |
| HTTP | FastAPI + uvicorn |
| Database | PostgreSQL **17.11** (SQLAlchemy async, Alembic) |
| Vectors | Qdrant **v1.19.2** (dense + BM25 sparse hybrid / RRF) |
| LLM / embeddings | OpenAI-compatible API (`openai` SDK). **No offline Fake providers.** |
| Default models | Chat `gpt-6-luna`; optional Sol `gpt-6.1-sol`; embed `text-embedding-3-small` @ 1536d |
| Tooling | ruff, mypy (strict), pytest, pip-audit, gitleaks |

## Quick start (local)

```bash
cp .env.example .env
# Set POSTGRES_PASSWORD and OPENAI_API_KEY in .env

docker compose up -d postgres qdrant
uv sync
uv run alembic upgrade head
uv run rag ingest --source data/knowledge-base
uv run rag index verify
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Windows-friendly alternative (SelectorEventLoop for Psycopg):

```bash
uv run python -m app
```

Default host binds (Compose → localhost only):

| Service | Host port |
|---|---|
| App | `8000` |
| Postgres | `5433` → container `5432` |
| Qdrant | `6333` |

Checks:

- `GET /health` - process up (`{"status":"ok"}`), no storage
- `GET /ready` - schema revision + active generation + Qdrant alias agree (`ready` / `not_ready`)
- `GET /openapi.json` - OpenAPI
- UI: `http://127.0.0.1:8000/`

## Cloud / Compose

Local [`docker-compose.yml`](docker-compose.yml): `postgres`, `qdrant`, optional `app` (read-only root FS, `cap_drop: ALL`, non-root in image). Prefer running only infra locally and serving the API with uvicorn/`python -m app`.

Cloud-oriented template: [`.env.cloud.example`](.env.cloud.example) with [`docker-compose.cloud.yml`](docker-compose.cloud.yml). Keep Postgres/Qdrant off the public internet; use SSL (`POSTGRES_SSLMODE=verify-full` when required). Never publish `5432` / `6333` on a public interface.

## Configuration

Copy [`.env.example`](.env.example) - placeholders only; never commit `.env`. Defaults also live in [`app/constants.py`](app/constants.py); full settings surface in [`app/config.py`](app/config.py).

### App / public posture

| Variable | Role |
|---|---|
| `APP_ENV` / `APP_HOST` / `APP_PORT` | Runtime identity and bind |
| `PUBLIC_MODE` | Stricter public-demo posture; requires `X-Client-Id`; forbids debug trace dir |
| `CORS_ORIGINS` | Comma-separated; empty = same-origin only |
| `DEBUG_TRACE_DIR` | Optional content sidecars (alias `MANUAL_QA_TRACE_DIR`); leave unset normally |

### Postgres / Qdrant / corpus

| Variable | Role |
|---|---|
| `POSTGRES_*` / `DATABASE_*` | Connection, pool, statement/lock timeouts, SSL |
| `QDRANT_URL` / `QDRANT_HTTP_PORT` / `QDRANT_TIMEOUT_SECONDS` | Vector store |
| `QDRANT_ACTIVE_ALIAS` | Default `kb_active` |
| `QDRANT_COLLECTION_PREFIX` | Default `kb` |
| `QDRANT_API_KEY` | Optional |
| `DEFAULT_CORPUS_NAME` | Default `flowdesk` |
| `INDEX_RETENTION_PREVIOUS` | Prior generations kept (default `2`) |

### Retrieval / Direct Grounded

| Variable | Role |
|---|---|
| `RETRIEVAL_DENSE_PREFETCH` / `RETRIEVAL_SPARSE_PREFETCH` | Prefetch sizes (default 30/30) |
| `RETRIEVAL_FUSED_LIMIT` | Fused hit cap (default 20) |
| `RETRIEVAL_EXACT_DENSE` | Exact dense search when true |
| `EVIDENCE_TOKEN_BUDGET` | Packed evidence budget (default 6000) |
| `QUERY_EMBEDDING_LRU_SIZE` / `QUERY_EMBEDDING_TTL_SECONDS` | Query embedding cache |
| `ANALYSIS_MAX_OUTPUT_TOKENS` | FULL analysis cap |
| `DIRECT_GROUNDED_ROUTE` | `on` / `off` |
| `DIRECT_GROUNDED_MAX_OUTPUT_TOKENS` | DG output cap (default 2200) |

### OpenAI / spend / concurrency

| Variable | Role |
|---|---|
| `OPENAI_API_KEY` | Required (nonempty) |
| `OPENAI_MODEL` | Default chat model |
| `QUALITY_PROFILE` | `luna` (default) or `sol` |
| `OPENAI_QUALITY_MODEL` | Optional Sol model override |
| `OPENAI_TIMEOUT_SECONDS` | Provider timeout |
| `EMBEDDING_MODEL` / `EMBEDDING_DIMENSIONS` | Embeddings |
| `DEMO_SPEND_CAP_USD` / `MONTHLY_SPEND_CAP_USD` | Process-local spend caps |
| `REQUEST_DEADLINE_SECONDS` | Ask wall-clock deadline (HTTP **504** on expiry) |
| `ASK_MAX_ACTIVE` / `ASK_QUEUE_SIZE` / `ASK_QUEUE_TIMEOUT_SECONDS` | Process-local ask gate |

## Corpus and generations

Clean corpus: [`data/knowledge-base/`](data/knowledge-base/) - 18 Markdown documents with YAML front matter (`document_id`, `title`, `version`, `status`, `authority`, `effective_from` / `effective_to`, `topics`, …).

Negative / adversarial corpora live under `tests/fixtures/corpus/` (`archived`, `conflict`, `draft`, `future`, `guide`, `malicious`) for eval and security - not the clean tree.

Ingestion (`uv run rag ingest --source data/knowledge-base`) fingerprints content + prompts + models, then:

| Outcome | Meaning |
|---|---|
| `no_op` | Active fingerprint already matches |
| `built` | New generation built and published |
| `reactivated` | Prior matching generation reactivated |
| `dry_run` | Validation only (`--dry-run`) |

Publish uses Qdrant alias `kb_active` by default. Answers bind to the **active indexed generation**. Validator: `uv run python scripts/validate_corpus.py`.

## Operator CLI

Console script: `rag` → `app.cli:main` (`uv run rag …`).

### Ingest and index

```bash
uv run rag ingest --source data/knowledge-base
uv run rag ingest --source data/knowledge-base --dry-run
uv run rag ingest --source data/knowledge-base --corpus flowdesk

uv run rag index inspect
uv run rag index verify
uv run rag index activate <generation_id>
uv run rag index reconcile
uv run rag index prune
```

| Command | Purpose |
|---|---|
| `ingest` | Build or reuse a generation (`--source` required; `--corpus`, `--dry-run`) |
| `index inspect` | Corpus id, active generation, alias, generation list |
| `index verify` | Active collection point count vs Postgres children |
| `index activate` | Publish a validated generation |
| `index reconcile` | Reconcile index/DB state |
| `index prune` | Drop retained generations per retention policy |

### Retrieve and ask

```bash
uv run rag retrieve --question "What is the Team monthly price before taxes?"
uv run rag retrieve --question "..." --mode hybrid --trace
uv run rag ask --question "What is the Team monthly price before taxes?" --trace
```

| Flag | Applies to | Notes |
|---|---|---|
| `--question` | both | Required |
| `--mode` | both | `hybrid` (default) / `dense` / `sparse` |
| `--trace` | both | Stage latency / route markers |
| `--no-expand` | both | Skip neighbor/parent expansion |
| `--raw` | retrieve | Skip query analysis |
| `--analyze` | retrieve | Force analysis path |

### Eval

```bash
uv run rag eval retrieval
uv run rag eval retrieval --metric coverage --config hybrid --split dev
uv run rag eval answers --split dev
uv run rag eval conversation
uv run rag eval autonomy
uv run rag eval summary
uv run rag eval performance --allow-limitations
```

| Subcommand | Default data | Gate (exit 0) |
|---|---|---|
| `retrieval` | `eval/cases.jsonl`, `eval/configurations.yaml` | group coverage ≥ 0.95 (0.85 for `multi_source`) |
| `answers` | `eval/cases.jsonl` | citation_validity = 1.0; critical_unsupported = 0; injection_executed = 0 |
| `conversation` | `eval/conversations.jsonl` | follow-up ≥ 0.93; slot preservation ≥ 0.95 when slots expected |
| `autonomy` | `eval/autonomy.jsonl` | pass_rate ≥ 0.85 |
| `summary` | `eval/summary_cases.jsonl` | slot ratio ≥ 0.95 |
| `performance` | `eval/performance.yaml` + questions | cost/latency targets; `--allow-limitations` exits 0 despite known misses |

Performance writes `reports/performance.json` (gitignored). Useful flags: `--cases`, `--corpus`, `--pricing`, `--output`, `--split`, `--config`, `--metric`.

### Sessions

```bash
uv run rag sessions purge --limit 100
uv run rag sessions rebuild-summary --session-id <uuid> --client-id <id> --token <token>
```

`purge` deletes expired sessions (no AI). `rebuild-summary` rebuilds typed summary from original user messages.

## HTTP API

Routers in `app/main.py`. Headers: `X-Request-Id` (echoed when provided), `X-Client-Id` (required when `PUBLIC_MODE=true`; otherwise default `local-demo-client`), `X-Session-Token` for session routes / sessioned ask. Web UI sends `X-Client-Id: web-ui`.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | Process liveness |
| `GET` | `/ready` | Schema + active generation + Qdrant alias |
| `GET` | `/` | Ask UI (`app/web/index.html`) |
| `GET` | `/static/*` | Static UI assets |
| `GET` | `/openapi.json` | OpenAPI schema |
| `POST` | `/v1/ask` | Grounded ask |
| `GET` | `/v1/sources` | Paginated active documents (`limit`, `after_id`) |
| `GET` | `/v1/sources/{document_id}` | Sanitized canonical Markdown (`?generation=`) |
| `POST` | `/v1/sessions` | Create session → `session_id`, opaque `token`, `revision`, expiry |
| `GET` | `/v1/sessions/{session_id}/messages` | List messages (client id + token) |
| `DELETE` | `/v1/sessions/{session_id}` | Delete session + cascade |

### Ask request / response (sketch)

Request (`AskRequest`): `question` (max 2000 chars), `answer_language` (default `auto`), optional `session_id`, `client_turn_id`, `expected_revision`.

Response (`AskResponse`): `request_id`, `status`, `answer`, `grounded`, `coverage`, `claims`, `sources`, `history_sources`, `unanswered_parts`, `clarification_question`, `reason_code`, language fields, `index_generation`, `model_profile`, optional `session` (`session_id`, `revision`, `client_turn_id`).

Errors of note:

- Spend overage → `SPEND_CAP` (non-retryable)
- Wall-clock deadline → HTTP **504** `REQUEST_DEADLINE`
- Body too large → **413**
- Soft pipeline failures often HTTP **200** with `status=error`

```bash
curl -s http://127.0.0.1:8000/ready

curl -s -X POST http://127.0.0.1:8000/v1/ask \
  -H "Content-Type: application/json" \
  -d "{\"question\":\"What is the Team monthly price before taxes?\",\"answer_language\":\"auto\"}"
```

Sessioned asks: create via `POST /v1/sessions`, then send `X-Client-Id`, `X-Session-Token`, and body fields `session_id` / `expected_revision` / `client_turn_id`. Full contracts: OpenAPI.

## Web UI

Served at `/` from [`app/web/`](app/web/) (`index.html`, `app.js`, `styles.css`). Brand: FlowDesk.

- Locales on disk: `app/web/locales/en.json`, `app/web/locales/ru.json`. Runtime UI currently always fetches `/static/locales/en.json`. Backend strings also use `app/texts/locales/{en,ru}.json`.
- **New chat** creates a new server session without deleting the previous one.
- **Delete** cascades delete of the current server session.
- Features: ask form, claims/sources drawer, history, cancel in-flight fetch, privacy notice.

## Pipeline deep dive

**Ingestion** (`app/services/ingestion.py`, `app/ingestion/`, `app/indexing/`): discover Markdown → fingerprint → preflight (no-op / reactivate / build) → parse/chunk → Postgres documents/sections/chunks → embed children into a generation-scoped Qdrant collection → sample verify → publish alias with retention.

**Retrieval** (`app/services/retrieval.py`, `app/retrieval/`): resolve published generation → dense and/or sparse (BM25) search with prefetch/fusion (RRF hybrid) → lifecycle filters → optional parent/neighbor expansion → hydrate from Postgres → pack into token-budgeted `PackedEvidence`. Modes: `dense` / `sparse` / `hybrid`. Query embeddings: LRU + Postgres embedding cache.

**Ask** (`app/services/ask_pipeline.py`, `app/services/direct_grounded.py`): DG or FULL as above; session path adds memory packing, revision/idempotency, and summary triggers (`SUMMARY_TRIGGER_TURNS` / `SUMMARY_TRIGGER_TOKENS`).

**Validation** (`app/validation/`): citations, numbers, conflicts, hypothesis/absence coverage, status alignment - deterministic gates after model output.

Prompts: `app/prompts/`. Domain models/enums: `app/domain/`.

## Evaluation

Offline gold under [`eval/`](eval/). Do not feed required facts, expected statuses, or reviewer notes to the runtime model ([eval/rubric.md](eval/rubric.md)).

| File | Role |
|---|---|
| `cases.jsonl` | Standalone answer cases (80; 55/25 split per rubric) |
| `conversations.jsonl` | Conversation suites (12) |
| `autonomy.jsonl` | Autonomy / metamorphic cases (20) |
| `summary_cases.jsonl` | Summary slot-preservation cases |
| `performance_questions.jsonl` | Cost/latency question mix |
| `performance.yaml` | Eval model rates + cost/latency targets for `rag eval performance` |
| `configurations.yaml` | Retrieval profiles / ablations |
| `fact_catalog.yaml` | Gold facts referenced by `required_fact_ids` |
| `rubric.md` | Scoring rules |

Runtime scorers: `app/evaluation/`.

**Spend vs eval pricing:**

- Runtime caps: [`app/cost/pricing.yaml`](app/cost/pricing.yaml) + `SpendTracker` (`DEMO_SPEND_CAP_USD` / `MONTHLY_SPEND_CAP_USD`)
- Eval performance rates/targets: `eval/performance.yaml` (operator artifact, not an SLA)

Manual QA artifacts under `tmp/` are local-only and gitignored - not CI.

## Tests and CI

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy
uv run python scripts/validate_corpus.py
uv run alembic upgrade head
uv run pytest -m "not real_openai"
uv run pytest tests/unit tests/architecture -v
uv run pytest tests/integration -v
uv run pytest -m "compatibility and not real_openai" tests/compatibility -v
uv run pip-audit
```

Pytest markers: `integration`, `compatibility`, `real_openai` (live provider; excluded by default addopts).

CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)): format, lint, mypy, corpus validate, migrations, integration, alembic check, unit + architecture, pip-audit, compatibility (Postgres + Qdrant services), Docker build (non-root uid 10001 + `/health`), gitleaks.

## Project structure

```text
app/
  api/            Routes, schemas, deps, errors, concurrency
  services/       Ask pipeline, Direct Grounded, ingestion, retrieval, conversations
  understanding/  Query analysis, risk router, referents
  validation/     Citations, numbers, conflicts, absence/hypothesis, statuses
  retrieval/      Hybrid search, packing, multipart, recovery
  ingestion/      Markdown parse, chunking, quality
  indexing/       Embeddings, fingerprints, publication, reconciliation
  repositories/   Postgres UoW, Qdrant, embedding cache
  conversation/   Memory pack, summarization
  providers/      OpenAI LLM/embeddings, deadline, retry
  evaluation/     CLI eval scorers
  cost/           Runtime spend tracker + pricing.yaml
  prompts/        LLM prompt text files
  web/            Static ask UI + locales
  texts/          API/CLI/user-facing strings + locales
  observability/  Structured logs, latency stages, debug traces
  domain/         Models, enums, errors
  cli.py          rag entrypoint
  main.py         FastAPI application
  __main__.py     Windows-safe uvicorn launcher
  config.py       Settings from env
  constants.py    Defaults and protocol constants
data/knowledge-base/   Clean FlowDesk corpus
eval/                  Offline gold + rubric + performance pricing
migrations/            Alembic
scripts/               validate_corpus.py (CI)
tests/                 unit, integration, api, architecture, security, compatibility, fixtures
reports/               CLI eval output (.gitkeep; generated JSON gitignored)
tmp/                   Local runtime / manual QA (gitignored)
```

## Observability / ops

- Ask path records typed stage latency; CLI `--trace` prints route markers and stages.
- Public `AskResponse` does **not** expose route choice, latency breakdown, or `llm_calls`. Use CLI traces or `DEBUG_TRACE_DIR` sidecars (forbidden when `PUBLIC_MODE=true`).
- Spend tracker and ask concurrency gate are **process-local** (not distributed).
- Structured events include ask started/finished/rejected, soft errors, spend cap (see `app/constants.py` `EVENT_*`).

## Limitations

- English-first evaluation; other languages are best effort.
- Answers bind to the **active indexed generation** - corpus edits need re-ingest/re-index.
- Demo spend caps and ask concurrency limits can reject traffic.
- Negative corpora (conflict/injection/archived) are separate fixtures, not the clean tree.
- No offline Fake LLM: a real OpenAI-compatible key is required for provider paths.
- Spend and ask gates are not multi-process / multi-host coordinated.
- Injection hardening is layered, not a guarantee.
