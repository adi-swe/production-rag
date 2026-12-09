# Production RAG System

An arXiv paper curator built with FastAPI and PostgreSQL, with services for paper ingestion and retrieval.

## Make shortcuts

Run `make` from the project root to list the available targets. For the Docker
stack, run `make up`, then `make health`. To stop it and keep its data, run
`make stop`. For local Python development, run `make setup` and `make test`.

The host-side targets `migrate`, `serve`, `ingest`, `index`, and `rebuild-index` use the
`.env` settings below. Set the database and search hostnames to `localhost`
when using Docker for those services and running the commands on your machine.

```bash
make services
make migrate
make ingest INGEST_ARGS='--category cs.IR --limit 10 --metadata-only'
make index
```

The import and export use `data/chunks.jsonl` by default. Override
`CHUNKS_FILE` on both commands to use a different file.

Run `make rebuild-index` after updating or deleting papers in PostgreSQL.
This rebuilds BM25 from stored PDF text and uses abstracts for papers without
usable parsed text. OpenSearch switches to the replacement index after every
chunk has been indexed and verified. Search then reflects the PostgreSQL
snapshot, including the removal of obsolete or export-only chunks. Run JSONL
imports separately from rebuilds. To intentionally publish an empty index,
run `uv run --locked python -m src.services.opensearch --rebuild --allow-empty`.

## Run locally for development

### Prerequisites

- Python 3.12 (the project requires `>=3.12,<3.13`).
- `uv` for installing dependencies from `uv.lock`.
- Docker Desktop, or Docker Engine with the Docker Compose plugin, running on your machine.

Run all commands below from the project root. The shell commands use macOS/Linux syntax.

### 1. Install Python dependencies

```bash
uv sync --frozen --python 3.12
```

This creates a `.venv` and installs the runtime and development dependencies. Declare dependencies in `pyproject.toml` and update `uv.lock` with `uv lock`. Commands prefixed with `uv run` use this environment automatically.

### 2. Configure the environment

If you do not already have a `.env` file, copy the example:

```bash
cp .env.example .env
```

For an API running directly on your machine, update these values in `.env`:

```dotenv
POSTGRES_DATABASE_URL=postgresql+psycopg2://rag_user:rag_password@localhost:5432/rag_db
OPENSEARCH__HOST=http://localhost:9200
OLLAMA_HOST=http://localhost:11434
REDIS__HOST=localhost
TELEGRAM__ENABLED=false
LANGFUSE__ENABLED=false
```

Use `localhost` for services accessed from your machine. Names such as `postgres`, `opensearch`, and `redis` resolve inside the Docker Compose network.

The API checks PostgreSQL for readiness and uses OpenSearch for BM25 search. API startup and keyword search require no embedding API key or Ollama model.

### 3. Start PostgreSQL and apply migrations

```bash
docker compose up -d --wait postgres
uv run alembic upgrade head
```

PostgreSQL is available on port `5432`, using database `rag_db`, username `rag_user`, and password `rag_password`.

### 4. Start the API

```bash
uv run uvicorn src.main:app --reload --host 127.0.0.1 --port 8000
```

Open:

- API documentation: <http://localhost:8000/docs>
- Health endpoint: <http://localhost:8000/api/v1/health>

From another terminal, verify the API responds:

```bash
curl --fail http://localhost:8000/api/v1/health
```

The endpoint checks PostgreSQL on each request. It returns HTTP 200 with `"status":"ok"` when the database responds and HTTP 503 with `"status":"degraded"` when the database is unavailable.

### 5. Stop the project

Press `Ctrl+C` in the API terminal, then stop the containers:

```bash
docker compose down
```

Docker keeps database data in its named volume for the next startup.

## Ingest a bounded arXiv batch

With PostgreSQL running and migrations applied, run ingestion from the project
root. The CLI accepts at most 20 papers. Pin both dates when you want to retry
the same selection.

```bash
uv run python -m src.services.ingestion \
  --category cs.IR --from-date 2026-12-01 --to-date 2026-12-02 \
  --limit 10 --chunks-out data/chunks.jsonl
```

The example writes JSON Lines to `data/chunks.jsonl`. Create the parent directory
first if you use a custom path. Each chunk carries its versioned arXiv ID,
source URL, cleaned-text offsets, and a `content_kind` of `pdf` or `abstract`.
Use `--metadata-only` for a run that saves metadata and prepares chunks from
abstracts without downloading PDFs.

Rerunning the same selection reuses parsed text from PostgreSQL when the paper
version and Docling version and options match. Errors leave metadata in the
database and are reported in the JSON summary. The command exits with status
1 if any paper or feed entry failed, even when it saved other papers and wrote
fallback chunks. Check the parser page and file-size limits in `.env.example`
before retrying a PDF that exceeds either bound.

## Index and search chunks

With OpenSearch and the updated API running, import an export from ingestion.
For a host-side CLI, set `OPENSEARCH__HOST=http://localhost:9200` in `.env`.

```bash
docker compose up -d --wait opensearch
uv run python -m src.services.opensearch data/chunks.jsonl
curl --fail-with-body http://localhost:8000/api/v1/hybrid-search/ \
  -H 'Content-Type: application/json' \
  -d '{"query":"passage retrieval","categories":["cs.IR"],"size":5,"from":0}'
```

Search returns BM25 matches with source URLs, cleaned-text offsets, and the
content kind when available. `size` allows 1–50 hits, `from` allows offsets
through 1000, and `latest_papers` sorts by publication date. An empty index
returns zero hits, and an unavailable OpenSearch service returns HTTP 503.

Reimporting identical chunks updates the same document IDs. The importer
reports failed writes and exits nonzero if any chunk fails. It keeps older
chunks that are absent from a newer export.

## Application CI

The [Application CI workflow](.github/workflows/application-ci.yml) runs for
pull requests into `main` and pushes to `main`. It installs Python dependencies
from the lockfile, validates the Compose configuration, runs pytest, applies
Alembic migrations to a fresh PostgreSQL service, and checks API readiness.
You can also run it manually from GitHub Actions.

## Start the full stack locally with Docker

This repository has no separate frontend app; use the API docs and service dashboards listed below. This containerized flow only requires Docker with Compose; Python and `uv` are needed for the local development flow above. Stop any local API process using port `8000` before starting.

To run the API and supporting services entirely in containers, create `.env` from `.env.example` if needed, then run:

```bash
docker compose up -d --build
docker compose ps -a
docker compose logs -f api
```

Compose applies database migrations before starting the API and overrides the API's service addresses with Docker network hostnames. The API is available at <http://localhost:8000/docs> once startup completes. The default stack also starts PostgreSQL, Redis, OpenSearch, OpenSearch Dashboards, and Ollama; their initial startup can take a few minutes.

The `migrate` container should finish with exit code `0`. Press `Ctrl+C` to stop following logs. The containers keep running. The BM25 endpoint can search chunks after a JSONL import or a PostgreSQL rebuild. Question answering is a later phase.

### Service addresses and verification

- API docs: <http://localhost:8000/docs>
- API health: <http://localhost:8000/api/v1/health>
- OpenSearch: <http://localhost:9200>
- OpenSearch Dashboards: <http://localhost:5601>
- Ollama: <http://localhost:11434>
- PostgreSQL: `localhost:5432` (database `rag_db`, user `rag_user`, password `rag_password`).
- Redis: `localhost:6379` (no password).

Verify the services after startup:

```bash
curl --fail http://localhost:8000/api/v1/health
curl --fail http://localhost:9200/_cluster/health
docker compose exec redis redis-cli ping
docker compose exec ollama ollama list
```

The API should return `"status":"ok"` and Redis should return `PONG`. Ollama starts without a downloaded model. For experiments that need the model configured in `.env`, download it separately (replace the name if you changed `OLLAMA_MODEL`):

```bash
docker compose exec ollama ollama pull llama3.2:1b
```

### Start every service, including Airflow and Langfuse

Airflow and Langfuse are optional and excluded from default startup. To include both:

1. In `.env`, replace `LANGFUSE_ENCRYPTION_KEY` with the output of `openssl rand -hex 32`. Set your own `LANGFUSE_NEXTAUTH_SECRET`, `LANGFUSE_SALT`, `LANGFUSE_REDIS_PASSWORD`, `LANGFUSE_MINIO_ACCESS_KEY`, and `LANGFUSE_MINIO_SECRET_KEY`.
2. Start both Compose profiles:

```bash
docker compose --profile orchestration --profile observability up -d --build
docker compose --profile orchestration --profile observability ps -a
```

Additional interfaces:

- Airflow: <http://localhost:8080>. Check `docker compose logs airflow` for startup and login details.
- Langfuse: <http://localhost:3001>. Compose initializes a local account with email `admin@example.com` and password `admin123`.
- Object storage console: <http://localhost:9091>, using the MinIO credentials configured in `.env`.

To enable only one optional component, use either command:

```bash
docker compose --profile orchestration up -d --build
docker compose --profile observability up -d --build
```

For application tracing, create API keys in the Langfuse project and set `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_ENABLED=true`, and `LANGFUSE__ENABLED=true` in `.env`. Recreate the API with `docker compose up -d api` after changing its environment. The commented-out tracing initialization in `src/main.py` also needs to be enabled before the API emits traces.

### Stop the stack

For the default stack:

```bash
docker compose down
```

If you enabled optional services, include both profiles when stopping:

```bash
docker compose --profile orchestration --profile observability down
```

Named volumes retain databases, models, and other service data. Adding `--volumes` to `down` deletes that data.

## Troubleshooting

- **Database hostname cannot be resolved:** use `localhost` in `.env` when running the API or Alembic on your machine; `postgres` is the Docker network hostname.
- **Database connection refused:** confirm Docker is running and check `docker compose ps` and `docker compose logs postgres`.
- **Port already in use:** stop the process using port `5432` or `8000`, or adjust the relevant Compose port mapping and local connection settings.
- **Migration failure:** inspect `docker compose logs migrate` for the containerized setup, or rerun `uv run alembic upgrade head` for the local setup after fixing the database connection.
