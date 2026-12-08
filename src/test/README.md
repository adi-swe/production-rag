# Offline tests

Install development dependencies with `uv sync --dev`, then run:

```sh
uv run pytest
```

Tests use temporary directories, deterministic fixtures, and mocked HTTP clients.
They do not require arXiv access, PostgreSQL, OpenSearch, or PDF model downloads.

The two strict expected failures in `test_chunking.py` document known
application bugs: semantic chunking of one sentence and sentence chunking with
zero overlap. After repairing each bug, remove its `xfail` marker. Strict mode
reports an unexpected pass as a failure so these markers cannot silently remain.

These checks do not verify live database migrations, PDF extraction, indexing,
or the full ingestion pipeline.
