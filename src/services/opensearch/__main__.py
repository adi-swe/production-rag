"""Index a chunk export or rebuild BM25 search from PostgreSQL."""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from opensearchpy import OpenSearchException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy.exc import SQLAlchemyError

from src.db.factory import make_database
from src.services.opensearch.factory import make_opensearch_client_fresh
from src.services.opensearch.rebuild import rebuild_chunk_index


class ExportedChunk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_id: str = Field(min_length=1, max_length=512)
    document_id: str = Field(min_length=1)
    chunk_index: int = Field(ge=0)
    text: str = Field(min_length=1)
    start_idx: int = Field(ge=0)
    end_idx: int = Field(gt=0)
    source: str = Field(min_length=1)
    metadata: dict[str, Any]

    @model_validator(mode="after")
    def check_span(self) -> "ExportedChunk":
        if self.end_idx - self.start_idx != len(self.text):
            raise ValueError("chunk text length must match its source span")
        return self


def load_chunks(path: Path) -> list[dict]:
    chunks = []
    ids = set()
    with path.open(encoding="utf-8") as source:
        for line_number, line in enumerate(source, start=1):
            if not line.strip():
                continue
            try:
                chunk = ExportedChunk.model_validate_json(line)
            except ValidationError as exc:
                issue = exc.errors(include_input=False, include_context=False)[0]
                field = ".".join(map(str, issue["loc"])) or "record"
                raise ValueError(f"{path}:{line_number}: {field}: {issue['msg']}") from exc
            if chunk.chunk_id in ids:
                raise ValueError(f"{path}:{line_number}: duplicate chunk ID")
            ids.add(chunk.chunk_id)
            chunks.append({"chunk_data": chunk.model_dump()})
    return chunks


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("chunks", nargs="?", type=Path, help="JSON Lines file written by ingestion --chunks-out")
    source.add_argument("--rebuild", action="store_true", help="Replace the search index with chunks from PostgreSQL")
    parser.add_argument("--allow-empty", action="store_true", help="Allow a rebuild to publish zero chunks")
    args = parser.parse_args(argv)
    if args.allow_empty and not args.rebuild:
        parser.error("--allow-empty requires --rebuild")
    try:
        chunks = None if args.rebuild else load_chunks(args.chunks)
        if chunks == []:
            print(json.dumps({"success": 0, "failed": 0}))
            return 0
        client = make_opensearch_client_fresh()
        try:
            if chunks is None:
                database = make_database()
                try:
                    with database.get_session() as session:
                        results = rebuild_chunk_index(client, session, allow_empty=args.allow_empty)
                finally:
                    database.teardown()
            else:
                client.ensure_chunk_index()
                results = client.bulk_index_chunks(chunks)
        finally:
            client.client.close()
    except (OSError, ValueError, OpenSearchException, SQLAlchemyError) as exc:
        print(f"Chunk indexing failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(results))
    return 1 if results["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
