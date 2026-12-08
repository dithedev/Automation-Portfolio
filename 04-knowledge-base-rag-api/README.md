# Knowledge Base RAG API

> A production-minded RAG system that answers questions over a versioned SaaS knowledge base, cites the exact evidence behind each claim, and refuses to invent unsupported product facts.

![Knowledge Base RAG API](assets/knowledge-base-rag-api-banner.png)

This portfolio project demonstrates the engineering behind a reliable AI knowledge assistant: versioned ingestion, hybrid retrieval, structured LLM output, deterministic validation, conversation memory, evaluation, and operational safeguards.

The demo product and corpus are fictional. **FlowDesk**, its plans, prices, limits, and policies are synthetic data created for testing.

## Business Problem

Product information is often spread across pricing pages, policy documents, integration guides, troubleshooting notes, and older document versions. A basic chatbot can produce a fluent answer while still:

- inventing a price, limit, or policy;
- using an outdated or draft document;
- missing an exception hidden near a general rule;
- citing a source that does not support the claim;
- treating missing information as if it were confirmed;
- carrying an incorrect answer into the next conversation turn.

For business knowledge bases, a confident but unsupported answer is worse than a clear refusal.

## Solution

The system converts a Markdown knowledge base into a versioned PostgreSQL and Qdrant index, retrieves relevant evidence with dense and sparse search, and asks the LLM to produce structured claims rather than unrestricted prose.

Before a response is published, backend validators check its citations, numeric values, evidence coverage, conflict handling, absence claims, and final status. If the evidence is incomplete or ambiguous, the API can return `partial`, `abstained`, `clarification`, or `conflict` instead of forcing an answer.

### What the system delivers

- evidence-grounded answers with source citations;
- safe abstention when the knowledge base does not support a claim;
- hybrid dense + BM25 retrieval with RRF fusion;
- version-aware indexing and atomic generation activation;
- multi-turn sessions with bounded, provenance-aware memory;
- deterministic post-LLM validation and one bounded repair attempt;
- evaluation suites for retrieval, answers, conversations, memory, cost, and latency;
- a FastAPI backend, operator CLI, and standalone web interface.

## Demo

The short demo shows a grounded answer, source inspection, safe refusal for unpublished information, and a multi-turn follow-up.

[![Watch the demo](assets/chat-demo-banner.png)](https://youtu.be/EWBUeDdu0eo)

## Architecture

```mermaid
flowchart TD
    A[Markdown knowledge base] --> B[Validate and parse]
    B --> C[PostgreSQL generation]
    B --> D[Dense and sparse index]
    D --> E[Qdrant generation collection]
    C --> F[Verify and activate]
    E --> F
    Q[Question and session context] --> R[Hybrid retrieval and evidence packing]
    F --> R
    R --> G[Direct Grounded LLM call]
    G --> V[Deterministic validation]
    V -->|publishable| O[Answer with citations]
    V -->|risk path| X[Verify and one repair]
    V -->|typed escalation| P[Full multi-part pipeline]
    X --> O
    P --> V
```

The default path is intentionally short: retrieve first, generate one structured answer, validate it, and publish only what the evidence supports. Complex or risky requests can escalate to the fuller analysis and per-part retrieval path.

## Why This Is Not a Naive Chatbot

| Risk | Engineering control |
|---|---|
| Invented facts | Every publishable claim must reference allowlisted evidence |
| Invented numbers | Numeric literals are checked against cited excerpts or validated derivations |
| Stale documentation | Answers bind to the active index generation |
| Draft or archived content | Lifecycle filters exclude non-current documents |
| Missing information | Omission is not treated as proof; unsupported claims are withheld |
| Conflicting sources | Conflict detection prevents silently choosing one value |
| Prompt injection in documents | Retrieved text is treated as untrusted data |
| Conversation drift | User context can resolve follow-ups, but KB facts are always re-retrieved |
| Endless retry loops | LLM calls, repair, retrieval recovery, time, and spend are bounded |

![Safe answer states](assets/safe-answer-states-banner.png)

## Key Features

### Versioned ingestion and publishing

The ingestion pipeline validates front matter, parses Markdown structure, creates parent and child chunks, stores canonical records in PostgreSQL, and indexes generation-scoped vectors in Qdrant.

A corpus fingerprint determines whether the operation builds a new generation, reuses the active one, or reactivates a previous match. Publishing switches the `kb_active` alias only after verification, reducing the risk of serving a partially built index.

### Hybrid retrieval

Dense semantic search and BM25 sparse search run against the same active generation. Results are fused with Reciprocal Rank Fusion, expanded with relevant parent or neighboring context, and packed into a fixed evidence-token budget.

### Structured, validated answers

The model returns atomic claims, evidence IDs, disposition, and a proposed response status. Backend code then validates:

- citation IDs and source spans;
- numeric support;
- claim-to-evidence alignment;
- multi-part question coverage;
- documented absence;
- conflicting evidence;
- final status consistency.

### Typed outcomes

The API distinguishes between:

| Status | Meaning |
|---|---|
| `answered` | The requested claim is supported |
| `partial` | Only part of the request is supported |
| `abstained` | The knowledge base does not support an answer |
| `clarification` | The request is ambiguous |
| `conflict` | Current evidence contains unresolved disagreement |
| `interaction` | The response continues a conversational workflow |
| `error` | A technical failure occurred |

Technical failures are not disguised as “no information found.”

### Bounded conversation memory

Sessions use an opaque token, revision checks, and idempotent client turn IDs. Memory helps resolve references such as “What about its annual total?”, while product facts are still retrieved from the current knowledge base.

Typed summaries retain user-provided constraints and discussed topics. Previous assistant messages never become trusted product evidence.

![Conversation memory](assets/conversation-memory-banner.png)

### Cost and reliability controls

- request-level wall-clock deadline;
- provider timeouts and bounded retries;
- process-local concurrency and queue limits;
- demo and monthly spend caps;
- query-embedding cache;
- structured stage latency and event logs;
- readiness checks across schema, PostgreSQL generation, and Qdrant alias state.

## Example

### Request

```bash
curl -s -X POST http://127.0.0.1:8000/v1/ask \
  -H "Content-Type: application/json" \
  -d '{
    "question": "What is the Team monthly price before taxes?",
    "answer_language": "auto"
  }'
```

### Response shape

```json
{
  "status": "answered",
  "answer": "The Team plan costs USD 24 per month before taxes.",
  "grounded": true,
  "coverage": "full",
  "claims": [
    {
      "claim_id": "c1",
      "text": "The Team plan costs USD 24 per month before taxes.",
      "source_ids": ["S1"]
    }
  ],
  "sources": [
    {
      "source_id": "S1",
      "document_id": "plans-overview"
    }
  ]
}
```

The exact response contract is available through `/openapi.json`.

## Tech Stack

| Layer | Technology |
|---|---|
| Runtime | Python 3.13, uv |
| API | FastAPI, Uvicorn, Pydantic v2 |
| LLM | OpenAI-compatible Responses API |
| Embeddings | `text-embedding-3-small` |
| Canonical storage | PostgreSQL 17, SQLAlchemy async, Alembic |
| Vector search | Qdrant 1.19, dense + BM25 sparse vectors, RRF |
| Frontend | Vanilla HTML, CSS, and JavaScript |
| Testing | pytest, httpx, integration and compatibility suites |
| Quality and security | ruff, mypy strict, pip-audit, gitleaks |
| Packaging and runtime | Docker Compose, GitHub Actions |

The core RAG orchestration is implemented with typed application interfaces rather than LangChain or LlamaIndex.

## Evaluation

Evaluation is kept separate from runtime data. Gold files describe expected facts, evidence groups, statuses, forbidden claims, and conversation behavior; they are used to score the live pipeline and are never passed to the model as hidden answers.

The repository includes:

- 80 standalone answer cases with development and held-out splits;
- 12 multi-turn conversation suites;
- 20 autonomy and metamorphic cases;
- summary slot-preservation cases;
- retrieval configuration and ablation profiles;
- performance questions with cost and latency targets;
- adversarial fixtures for conflicts, stale content, and prompt injection.

Release gates cover citation validity, unsupported critical claims, injection execution, retrieval coverage, follow-up handling, and summary preservation. Serious provider-quality runs require a real API key; local test stubs verify harness mechanics only.

## Project Structure

```text
app/
  api/            HTTP routes, schemas, errors, concurrency
  services/       Ask, retrieval, ingestion, and session workflows
  retrieval/      Hybrid search, fusion, expansion, and evidence packing
  ingestion/      Markdown parsing, chunking, and quality checks
  indexing/       Embeddings, fingerprints, generations, and publishing
  validation/     Citations, numbers, conflicts, absence, and statuses
  conversation/   Memory packing and typed summaries
  repositories/   PostgreSQL and Qdrant boundaries
  providers/      LLM and embedding clients
  evaluation/     Evaluation runners and scorers
  web/            Standalone chat interface
data/knowledge-base/   Synthetic FlowDesk corpus
eval/                  Gold datasets, rubric, and configurations
migrations/            Alembic migrations
tests/                 Unit, integration, API, security, and compatibility tests
assets/                README banners
docs/                  Technical operator reference
```

## Quick Start

### Requirements

- Python 3.13
- Docker and Docker Compose
- an OpenAI-compatible API key

### Run locally

```bash
cp .env.example .env
# Add POSTGRES_PASSWORD and OPENAI_API_KEY to .env

docker compose up -d postgres qdrant
uv sync
uv run alembic upgrade head
uv run rag ingest --source data/knowledge-base
uv run rag index verify
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Windows alternative:

```bash
uv run python -m app
```

Open:

- Web UI: `http://127.0.0.1:8000/`
- Health: `http://127.0.0.1:8000/health`
- Readiness: `http://127.0.0.1:8000/ready`
- OpenAPI: `http://127.0.0.1:8000/openapi.json`

## Useful CLI Commands

```bash
# Build or reuse an index generation
uv run rag ingest --source data/knowledge-base

# Inspect and verify the active index
uv run rag index inspect
uv run rag index verify

# Inspect retrieval or ask from the terminal
uv run rag retrieve --question "What is the Team monthly price?" --trace
uv run rag ask --question "What is the Team monthly price?" --trace

# Run evaluation suites
uv run rag eval retrieval
uv run rag eval answers --split dev
uv run rag eval conversation
uv run rag eval autonomy
uv run rag eval summary
uv run rag eval performance --allow-limitations
```

## API Overview

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/health` | Process liveness |
| `GET` | `/ready` | Database, schema, generation, and alias readiness |
| `POST` | `/v1/ask` | Submit a grounded question |
| `GET` | `/v1/sources` | List active source documents |
| `GET` | `/v1/sources/{document_id}` | Open a sanitized source document |
| `POST` | `/v1/sessions` | Create a conversation session |
| `GET` | `/v1/sessions/{session_id}/messages` | Read session history |
| `DELETE` | `/v1/sessions/{session_id}` | Delete a session and its messages |

## Testing and CI

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy
uv run python scripts/validate_corpus.py
uv run alembic upgrade head
uv run pytest -m "not real_openai"
uv run pip-audit
```

CI validates formatting, types, corpus structure, migrations, unit and integration behavior, architecture boundaries, dependency security, Docker startup, and secret leakage.

## Security and Privacy

- secrets are loaded from environment variables and are not sent to the browser;
- PostgreSQL and Qdrant bind to localhost in the local Compose profile;
- the application container runs as a non-root user with a read-only root filesystem;
- user questions and retrieved documents are treated as untrusted input;
- public mode requires a client identifier and disables content trace sidecars;
- sessions use opaque tokens and can be deleted through the API;
- no real customer data is included in the repository.

## Limitations

- English is the only language covered by the release-quality evaluation suite; other languages are best effort.
- A real provider key is required for LLM and embedding paths.
- Corpus changes require a new ingestion run before they become active.
- Demo spend caps and concurrency limits are process-local, not distributed across replicas.
- Conflict and adversarial corpora are test fixtures and are not part of the clean demo corpus.
- The project does not claim complete hallucination or prompt-injection prevention.
- This is a portfolio implementation and requires an independent security and infrastructure review before production use.

## Roadmap

- document upload for PDF and DOCX;
- website crawling and scheduled re-indexing;
- multi-tenant access control and document-level permissions;
- distributed rate limiting and spend coordination;
- optional reranking for larger corpora;
- richer operator trace and evaluation dashboards.

## Documentation

- [Technical reference](docs/technical.md)
- [Evaluation rubric](eval/rubric.md)
- [MIT License](LICENSE)

## License

Released under the [MIT License](LICENSE).

---

Built as a portfolio project to demonstrate Python backend development, RAG architecture, LLM safety controls, evaluation, and production-minded API design.
