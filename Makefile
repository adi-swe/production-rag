UV ?= uv
COMPOSE ?= docker compose
PYTHON_VERSION ?= 3.12
API_PORT ?= 8000
API_URL ?= http://127.0.0.1:$(API_PORT)
WAIT_TIMEOUT ?= 180
CHUNKS_FILE ?= data/chunks.jsonl
INGEST_ARGS ?= --limit 10

.DEFAULT_GOAL := help

.PHONY: help setup env test config up services ps stop migrate serve health ingest index rebuild-index bm25-pilot bm25-arxiv

help:
	@printf '%s\n' \
		'make setup       Create .env if missing and install locked Python dependencies' \
		'make test        Run the offline test suite' \
		'make config      Validate the Compose configuration' \
		'make up          Build and start the default Docker Compose stack' \
		'make services    Start PostgreSQL and OpenSearch for a host-side API' \
		'make ps          Show the status of all Compose services' \
		'make stop        Gracefully stop Compose services and keep their volumes' \
		'make migrate     Apply Alembic migrations using .env' \
		'make serve       Run the API locally with auto-reload' \
		'make health      Check API readiness' \
		'make ingest      Export an arXiv batch to CHUNKS_FILE' \
		'make index       Import CHUNKS_FILE into OpenSearch' \
		'make rebuild-index  Rebuild the OpenSearch index from PostgreSQL' \
		'make bm25-pilot  Run the synthetic BM25 experiment against local OpenSearch' \
		'make bm25-arxiv  Compare abstract and PDF retrieval on the pinned arXiv batch'

env:
	@if [ ! -e .env ]; then cp -n .env.example .env; fi

setup: env
	$(UV) sync --locked --python "$(PYTHON_VERSION)"

test:
	$(UV) run --locked pytest -q

config: env
	$(COMPOSE) --profile '*' config --quiet

up: env
	$(COMPOSE) up -d --build --wait --wait-timeout "$(WAIT_TIMEOUT)"

services: env
	$(COMPOSE) up -d --wait --wait-timeout "$(WAIT_TIMEOUT)" postgres opensearch

ps: env
	$(COMPOSE) --profile '*' ps -a

stop: env
	$(COMPOSE) --profile '*' stop --timeout 60

migrate: env
	$(UV) run --locked alembic upgrade head

serve: env
	$(UV) run --locked uvicorn src.main:app --reload --host 127.0.0.1 --port "$(API_PORT)"

health:
	curl --fail-with-body --silent --show-error "$(API_URL)/api/v1/health"
	@printf '\n'

ingest: env
	@mkdir -p "$$(dirname "$(CHUNKS_FILE)")"
	$(UV) run --locked python -m src.services.ingestion $(INGEST_ARGS) --chunks-out "$(CHUNKS_FILE)"

index: env
	$(UV) run --locked python -m src.services.opensearch "$(CHUNKS_FILE)"

rebuild-index:
	$(UV) run --locked python -m src.services.opensearch --rebuild

bm25-pilot:
	$(UV) run --locked python -m experiments.bm25_pilot

bm25-arxiv: env
	$(UV) run --locked python -m experiments.arxiv_bm25
