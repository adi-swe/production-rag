# Production Agentic RAG replication plan

Status: implementation in progress. Phases 0 and 1 are complete. Restartable ingestion is the next milestone.

Last status update: 9 December 2026. Checked items are implemented or verified as stated; unchecked items remain open, including partially implemented work.

Upstream scanned: 19 October 2026. Local file structure reviewed: 11 November 2026.

Reference: [jamwithai/production-agentic-rag-course](https://github.com/jamwithai/production-agentic-rag-course), `main` at commit `424a0eb99edf841994f2a9a053912b489d2a94ff`.

## Goal and approach

Extend this repository into an arXiv research assistant with the reference project's end-to-end capabilities: scheduled paper ingestion, PDF parsing, persistent metadata, keyword and semantic retrieval, grounded answers with citations, streaming chat, tracing, caching, and bounded agentic retrieval. Use the current `src` package layout and preserve the accepted decisions in [architecture-decision.md](architecture-decision.md).

Build a working vertical slice first: ingest a small paper collection, persist and index its text, retrieve relevant chunks, and answer a question with source links. Add scheduling, observability, and agent behavior once that slice works. The phases below are dependency ordered milestones, not calendar estimates.

## What was inspected

The scan covered the upstream tracked file inventory, dependency manifest, Compose configuration, API route registration, retrieval query builder and index mappings, indexing orchestration, chunker, agent graph/configuration, ingestion DAG, and test inventory. Local ingestion, document models, chunk strategies, existing tests, dependency files, and architecture documents were also reviewed. At the original scan, neither application was started. The local Compose stack has since been built and started (see status below); upstream runtime and test success remain unverified.

Key upstream implementation references, pinned to the scanned commit:

- [Dependencies](https://github.com/jamwithai/production-agentic-rag-course/blob/424a0eb99edf841994f2a9a053912b489d2a94ff/pyproject.toml): Python `>=3.12,<3.13`, FastAPI, SQLAlchemy, Docling, OpenSearch, Gradio, Redis, Langfuse, LangGraph, and Telegram support.
- [Infrastructure](https://github.com/jamwithai/production-agentic-rag-course/blob/424a0eb99edf841994f2a9a053912b489d2a94ff/compose.yml): API, PostgreSQL 16, OpenSearch 2.19 and Dashboards, Airflow, Ollama, Redis, plus Langfuse's PostgreSQL, Redis, ClickHouse, and MinIO dependencies. Gradio and Telegram code exist separately from these Compose services.
- [Ingestion DAG](https://github.com/jamwithai/production-agentic-rag-course/blob/424a0eb99edf841994f2a9a053912b489d2a94ff/airflow/dags/arxiv_paper_ingestion.py): setup → fetch/store → hybrid index → report → cleanup; weekday schedule at 06:00 UTC, retries, and one active run.
- [Indexer](https://github.com/jamwithai/production-agentic-rag-course/blob/424a0eb99edf841994f2a9a053912b489d2a94ff/src/services/indexing/hybrid_indexer.py): section-aware paper chunking, batched passage embeddings, metadata denormalization, bulk indexing, and reindex support.
- [Index mapping](https://github.com/jamwithai/production-agentic-rag-course/blob/424a0eb99edf841994f2a9a053912b489d2a94ff/src/services/opensearch/index_config_hybrid.py): text and metadata fields with 1,024-dimensional Jina v3 vectors.
- [API registration](https://github.com/jamwithai/production-agentic-rag-course/blob/424a0eb99edf841994f2a9a053912b489d2a94ff/src/main.py) and [routers](https://github.com/jamwithai/production-agentic-rag-course/tree/424a0eb99edf841994f2a9a053912b489d2a94ff/src/routers): health, hybrid search, regular/streaming answers, agentic answers, and feedback.
- [Agent graph](https://github.com/jamwithai/production-agentic-rag-course/blob/424a0eb99edf841994f2a9a053912b489d2a94ff/src/services/agents/agentic_rag.py): scope guardrail → retrieval tool → relevance grading → answer or query rewrite/retry. Defaults include two retrieval attempts, top-k three, and `llama3.2:1b`.
- [Tests](https://github.com/jamwithai/production-agentic-rag-course/tree/424a0eb99edf841994f2a9a053912b489d2a94ff/tests): unit, API, integration, and agent tests are present; use their coverage areas as a reference.

## Current local state and gaps

### Verified status — 9 December 2026

- Phase 0 and Phase 1 work and the follow-up fixes for the Copilot review are on the `feat/ingestion-pipeline` branch.
- Docker Compose: API, PostgreSQL, OpenSearch, Redis, Ollama, and Dashboards were healthy. API health returned HTTP 200; PostgreSQL readiness, Redis PING, OpenSearch cluster health (green), and Dashboards status were checked independently.
- Alembic migrations through `727f6de2a98c` applied successfully. A fixture paper survived a PostgreSQL service restart in a disposable database.
- API: `http://localhost:8000/docs`; health: `/api/v1/health`. The health endpoint now checks PostgreSQL. It returned HTTP 503 during a controlled database outage and HTTP 200 after recovery. Search, answer, and agent routers are pending.
- Dependency setup: Python 3.12, uv lockfile, runtime dependencies and a development group exist. Linux now selects CPU-only PyTorch/torchvision; the Docker image built successfully with this configuration. The setup notebook now uses uv and the obsolete `requirements.txt` was removed. Optional dependency groups belong to their feature phases.
- Latest offline test run passed all 59 tests. The previously expected failures for semantic single-sentence input and zero sentence overlap now pass.
- Security review followed by correctness review found no actionable issues in the ingestion reliability fixes. These were source reviews; no live-service security testing was performed.
- The setup notebook previously started Airflow and Langfuse and verified standalone Ollama generation with `llama3.2:1b`. A bounded ingestion run, retrieval evaluation, and end-to-end RAG verification remain open.

### Implemented foundations and remaining gaps

- `src/services/arxiv/client.py` and `src/services/ingestion/downloader.py`: metadata fetching and PDF downloading. The API client now downloads to a temporary file and atomically replaces the cache only after a completed transfer; interrupted and cancelled transfers are covered by tests.
- `src/services/ingestion/pipeline.py`: modular fetch → download → parse → store coordinator. Storage counts reflect independently committed papers; failed writes roll back and surface in the summary; metadata-only reruns preserve successful parsed content. Stage persistence, retry/skip orchestration, preprocessing/chunk integration, and a bounded CLI remain open.
- `src/services/pdf_parser/`: Docling adapter and parsed-content schemas exist. Versioned parsed-output caching and live parser validation remain open.
- `src/models/paper.py`, `src/repositories/paper.py`, and `migrations/`: paper metadata/content storage, unique arXiv identity, upserts, and initial schema exist. PostgreSQL verification covered concurrent metadata upserts, persisted processing fields, and restart durability. A live ingestion batch remains open.
- `src/services/processing/`: document/chunk abstractions, preprocessing, strategy manager, and four chunking strategies exist. Chunk text matches its source span, and IDs are stable for the same versioned paper, strategy, span, and content.
- `src/services/opensearch/`, `src/routers/`, and `src/schemas/api/`: search mappings/client/query code and route/schema scaffolds exist. Chunk indexing, active search/answer routes, generation services, and retrieval evaluation remain incomplete.
- `src/test/`: offline arXiv, chunking, query-builder, and ingestion reliability tests, plus a deterministic Atom fixture. Keep tests here by project convention.
- Dockerfile, Compose services, persistent volumes, migration startup, and configuration examples exist. Their presence does not establish completion of ingestion or the RAG application.

Fixed-size and recursive chunking use character sizes. The reference project's
word-based settings apply to a different chunking policy. See [Processing
Flow](flow.md) for units, offset semantics, and fixture usage. Semantic chunking
with real embeddings remains optional and outside the baseline.

Processing and ingestion now live under `src/services/processing/` and
`src/services/ingestion/`. Keep the ingestion coordinator modular: it delegates
fetching, parsing, persistence, and later indexing to independently testable services.

## Proposed package boundaries

Keep the existing repository structure. Add modules inside the current packages
only when a feature needs them; do not move existing code just to match the
reference project. Keep ingestion and processing independent of infrastructure.

```text
src/                        # application package (imports use src.*)
  __init__.py
  main.py                   # FastAPI entry point and lifespan
  config.py                 # typed settings and feature flags
  dependencies.py           # API dependency providers
  database.py               # database instance/session access
  exceptions.py             # shared application exceptions
  middlewares.py            # request logging and error middleware
  db/
    factory.py              # database construction
    interfaces/             # base and PostgreSQL adapters
  models/                   # existing SQLAlchemy models; extend in place
  repositories/             # existing persistence operations and upserts
  schemas/
    database/               # database configuration schema
    api/                    # API request/response schemas
    arxiv/                  # paper metadata and persistence schemas
    pdf_parser/             # parsed content schemas
  routers/                  # existing routes; implement and register incrementally
  services/
    arxiv/                  # arXiv API client
    ingestion/              # downloader, metadata, PDF download, coordinator
    pdf_parser/             # Docling parser adapter
    processing/             # document models, preprocessing, chunk strategies
    opensearch/             # existing mappings, client, and queries; extend in place
    indexing/               # add when chunk indexing is implemented
    embeddings/             # add when query/passage embeddings are implemented
    ollama/                 # add when generation is implemented
    agents/                 # add when bounded agent retrieval is implemented
    cache/                  # add when caching is implemented
    langfuse/               # add when tracing is implemented
    telegram/               # add when Telegram support is implemented
  test/                     # retain existing pytest location; add tests here
    fixtures/               # deterministic metadata/text/parser fixtures
airflow/                    # existing Airflow configuration
  dags/                     # thin scheduling wrappers as orchestration is added
migrations/                 # existing Alembic schema migrations; extend in place
notebooks/                  # exploration and experiments
docs/                       # architecture, flow, and replication plan
pyproject.toml              # dependency source of truth
uv.lock                     # reproducible dependency lockfile
Dockerfile                  # existing application image
compose.yml                 # existing services and optional profiles
.env.example                # configuration template
```

Keep API wiring in `src/main.py`, `src/dependencies.py`, `src/routers/`, and
`src/schemas/api/`. Keep service imports under `src.services.*`, persistence in
`src/models/` and `src/repositories/`, and tests in `src/test/`. Do not introduce
parallel top-level ingestion, processing, retrieval, generation, or observability
packages. Add a Gradio entry point only when the UI phase is implemented.

## Phase 0 — Reproducible baseline

Complete on 8 December 2026.

- [x] Define Python 3.12 and runtime and development dependencies in `pyproject.toml`, with `uv.lock` as the lockfile. Use CPU-only PyTorch for Linux.
- [x] Keep the existing package and test layout. Align notebook and documentation paths and add a tracked metadata fixture for chunking experiments.
- [x] Use the documented uv command for setup and remove the obsolete `requirements.txt`.
- [x] Document host and Compose configuration in `.env.example`.
- [x] Fix sentence zero overlap and semantic single-sentence handling. Verify source offsets, coverage, provenance, and stable chunk IDs. Document each strategy’s units.

Acceptance verified in a fresh copy without a pre-existing virtual environment
or `.env`. The documented install succeeded, all 50 offline tests passed,
and the chunking notebook ran against its fixture.

## Phase 1 — API, persistence, and core infrastructure

Complete on 9 December 2026.

- [x] Build and run the core Compose stack with persistent volumes, service health checks, and automatic migrations.
- [x] Make `GET /api/v1/health` check PostgreSQL. Verified HTTP 503 during a database outage and HTTP 200 after recovery. Compose checks its other services independently.
- [x] Add PDF path, processing stage, and failure details to the paper schema. Verified the full Alembic upgrade chain, legacy parsed-row backfill, and schema consistency with `alembic check`.
- [x] Use atomic PostgreSQL upserts keyed by versioned arXiv ID. Verified eight concurrent writes returned the same paper ID, a metadata-only update preserved parsed content, and the row survived a PostgreSQL service stop and start.

The PostgreSQL checks used disposable fixtures. Phase 2 will wire processing stages and failures into restartable ingestion.

## Phase 2 — Complete and restartable ingestion

Status: partial. The batch path persists each PDF outcome as it finishes and skips previously parsed paper versions. Parsed-output caching by parser version, chunk provenance, a bounded CLI, and the live acceptance run remain.

- [x] Preserve successful parsed content on metadata-only reruns; regression-tested.
- [x] Roll back failed per-paper writes, retain accurate committed counts, and expose storage errors; regression-tested with SQLite.
- [x] Publish downloaded PDFs atomically and clean temporary files on failure/cancellation; regression-tested.

- [ ] Connect existing arXiv metadata fetching and PDF downloads to the database repository, with explicit date/category limits, request timeouts, retries/backoff, and rate limiting.
- [ ] Add a Docling parser adapter returning text and optional section/page metadata. Cache parsed output by paper version and parser version.
- [ ] Extend `src/services/ingestion/pipeline.py`: paper → parse → preprocess → chunk → attach provenance. Preserve abstracts as a clearly labeled fallback when full text is unavailable.
- [x] Persist PDF stage and failure details per paper. Rerunning the same batch retries failed papers, skips parsed versions, and preserves completed writes if the rest of the batch is interrupted.
- [ ] Report partial metadata-fetch failures explicitly.
- [ ] Add a bounded CLI command to ingest a small fixture-backed batch before scheduling it.

Acceptance: ingest 10–20 papers; a second run adds no duplicate paper records; a failed PDF leaves usable metadata and an explicit retryable status. Offline fixtures cover malformed metadata and parse/download failures.

## Phase 3 — BM25 retrieval baseline

Status: Scaffolding exists; indexing, active API wiring, and evaluation remain.

- [ ] Add an OpenSearch client, explicit text/keyword/date mappings, bulk indexing, and deterministic IDs based on paper version, chunker version, and chunk index.
- [ ] Map `DocumentChunk` into search records with title, abstract, text, category, authors, publication date, source URL, section, and offsets.
- [ ] Add `POST /api/v1/hybrid-search/` with BM25 mode first, bounded pagination/top-k, category filters, and useful hit provenance.
- [ ] Handle partial bulk failures; replace obsolete chunks on paper updates. Keep PostgreSQL authoritative so the index can be rebuilt.
- [ ] Build 20–30 representative evaluation queries with expected relevant papers/chunks; record Recall@k, ranking quality, and latency as a baseline.

Acceptance: known fixture queries retrieve the expected papers, filters behave correctly, and reindexing does not multiply chunks. Record measured results rather than inventing a quality threshold.

## Phase 4 — Embeddings and hybrid retrieval

Status: Mapping/query scaffolding exists; embedding service and evaluated hybrid retrieval remain.

- [ ] Implement Jina v3 query/passage embedding methods with batching, API timeout/retry handling, and vector count/dimension validation. Match the upstream 1,024-dimensional mapping for initial parity.
- [ ] Add k-NN mapping and the reference's hybrid search behavior. Inspect and document its score combination before tuning; do not assume a particular fusion algorithm from the README.
- [ ] Version indexes and use aliases for schema/model changes; changing embedding dimension requires a new index and re-embedding.
- [ ] Preserve an explicit BM25 fallback when query embedding fails, and expose which mode actually ran.
- [ ] Compare BM25, vector, and hybrid retrieval over the same evaluation set. Record the tradeoff before changing chunk size or adding reranking.

Acceptance: batch/vector validation passes, hybrid search returns attributed hits, embedding outages exercise the lexical fallback, and evaluation results can be reproduced. Reranking is a later experiment, not required parity.

## Phase 5 — Grounded answers and streaming UI

Status: Pending. Ollama service is running, but no model is installed and generation/UI integration is absent.

- [ ] Add Ollama generation with explicit model preparation; start with upstream's `llama3.2:1b`, then measure answer quality before choosing a larger model.
- [ ] Add context selection/deduplication, a token budget, and a source-grounded prompt. Return paper titles, arXiv links, and chunk identity with answers.
- [ ] Implement regular and streaming `/api/v1` answer routes using the upstream route/schema definitions as the contract reference.
- [ ] Handle empty retrieval, generation timeouts, stream cancellation, and terminal stream errors. Return an evidence-insufficient response when appropriate.
- [ ] Add a Gradio client using the API, with streamed output and visible sources.

Acceptance: a user can ask a question over the ingested collection and receive a cited answer in the UI; empty evidence and interrupted streams have predictable behavior. This completes the first usable product slice.

## Phase 6 — Scheduling, cache, and tracing

Status: Pending integration. Redis is running; optional Airflow/Langfuse Compose profiles exist but were not started or validated.

- [ ] Wrap ingestion/indexing services in an Airflow DAG with bounded batches, retries, reports, and no catchup by default. Use the upstream weekday 06:00 UTC schedule as an explicit starting configuration.
- [ ] Pass paper IDs/status summaries between tasks rather than PDFs or large parsed documents. Scope cleanup to this project's temporary directory.
- [ ] Add Redis caching with configurable TTL; upstream's config defaults to six hours. Include query, filters, model, prompt/retrieval settings, and corpus/index version in keys.
- [ ] Add optional Langfuse spans for embedding, retrieval, generation, and agent execution plus feedback correlation. Keep cache/tracing outages from breaking otherwise valid answers.
- [ ] Add optional Compose profiles for Airflow, Dashboards, and the full Langfuse stack; document resource requirements after measuring locally.

Acceptance: rerunning an ingestion task is safe; repeated identical requests hit cache; a corpus change invalidates stale answers; a complete request trace is visible; cache/tracing failures degrade cleanly.

## Phase 7 — Bounded agentic RAG and Telegram

Status: Pending. Route scaffolding does not provide an implemented agent workflow.

- [ ] Implement LangGraph state/context and the reference graph: scope check → retrieval tool → document grading → generate, or rewrite → retrieve again; out-of-scope queries terminate early.
- [ ] Start with two retrieval attempts and top-k three for parity. Enforce attempt, graph recursion, timeout, and context limits independently of model decisions.
- [ ] Keep original and rewritten queries, retained sources, and execution events available for debugging. Define a clear no-evidence outcome after attempts are exhausted.
- [ ] Add `POST /api/v1/ask-agentic` and feedback support, then expose agent mode in Gradio.
- [ ] Add an optional Telegram bot using the same service/API; handle message length, concurrent users, token configuration, and shutdown.

Acceptance: deterministic tests exercise scope rejection, relevant-first-retrieval, rewrite success, exhausted attempts, and upstream service failure. An optional Telegram smoke test answers a question and includes source links.

## Verification and completion

Use offline unit tests for processing, query/schema construction, retry routing, and cache keys; API tests with fake clients for request validation and streaming behavior; and Docker-backed integration tests for persistence, real index queries, and reindex consistency. Keep live arXiv/Jina/Ollama checks separate from the default test suite.

The replication is complete when a fresh checkout can start the documented services, ingest a bounded collection twice without duplication, retrieve with BM25 and hybrid modes, produce sourced regular/streaming answers, execute the bounded agent, and demonstrate scheduling, cache invalidation, tracing, and optional Telegram access. Capture retrieval metrics and answer/citation review results. No numerical quality or latency claim is established by this scan.

## Deliberate adaptations and operational notes

- Reuse local document abstractions and strategy selection; add an index adapter rather than replacing the processing package with upstream schemas.
- Upstream Compose maps Langfuse to host port **3001**, although the README lists 3000. Derive the local runbook from actual configuration. Gradio and Telegram need explicit launch instructions or optional services.
- Upstream Compose includes development credentials and disabled OpenSearch security. Keep the initial reproduction local; require authentication, secret management, and appropriate network exposure before deployment.
- Add schema migrations and index versioning as explicit local requirements even where upstream bootstraps state in application startup.
- Avoid copying upstream cleanup commands that scan all of `/tmp`, or reset commands that remove persistent volumes.
- Pin dependency/image versions after a successful installation and smoke run; the upstream manifest has broad lower bounds and does not by itself guarantee compatibility with newly resolved releases.
- Preserve upstream MIT copyright/license notices if copying implementation. Deployment, provisioning paid services, and copying entire upstream modules are outside this planning change.

## Next implementation batch

1. Complete restartable ingestion: persisted stage/error state, skip/retry behavior, parsed-output caching, preprocessing/chunk provenance, and a bounded CLI.
2. Validate a bounded 10–20-paper run against PostgreSQL. Verify that reruns avoid duplicates, preserve successful content after failures, and retry failed papers.
3. Implement chunk indexing and activate BM25 retrieval, then measure fixture queries before adding embeddings and generation.

Keep changes inside the existing structure.
