"""Run a bounded arXiv ingestion batch against PostgreSQL."""

import argparse
import asyncio
import json
import re
import sys
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile

from src.config import get_settings
from src.db.factory import make_database
from src.exceptions import PipelineException
from src.services.arxiv.client import ArxivClient
from src.services.ingestion.pipeline import make_ingestion_pipeline
from src.services.pdf_parser.factory import make_pdf_parser_service

MAX_PAPERS = 20


def _write_chunks(path: Path, chunks: list[dict]) -> None:
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
            temporary = Path(output.name)
            for chunk in chunks:
                output.write(json.dumps(chunk, ensure_ascii=False) + "\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


async def _run(args: argparse.Namespace) -> dict:
    settings = get_settings()
    client = ArxivClient(settings.arxiv.model_copy(update={"search_category": args.category}))
    pdf_parser = None if args.metadata_only else make_pdf_parser_service()
    pipeline = make_ingestion_pipeline(client, pdf_parser, settings=settings)
    database = make_database()
    try:
        with database.get_session() as session:
            return await pipeline.fetch_and_process_papers(
                max_results=args.limit,
                from_date=args.from_date.strftime("%Y%m%d") if args.from_date else None,
                to_date=args.to_date.strftime("%Y%m%d") if args.to_date else None,
                process_pdfs=not args.metadata_only,
                db_session=session,
                include_chunks=args.chunks_out is not None,
            )
    finally:
        database.teardown()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=15, help=f"maximum papers to request (1–{MAX_PAPERS})")
    parser.add_argument("--category", help="arXiv category, e.g. cs.IR (defaults to ARXIV__SEARCH_CATEGORY)")
    parser.add_argument("--from-date", type=date.fromisoformat, metavar="YYYY-MM-DD")
    parser.add_argument("--to-date", type=date.fromisoformat, metavar="YYYY-MM-DD")
    parser.add_argument("--metadata-only", action="store_true", help="save metadata and use abstracts for chunks")
    parser.add_argument("--chunks-out", type=Path, help="write prepared chunks as JSON Lines")
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= MAX_PAPERS:
        parser.error(f"--limit must be between 1 and {MAX_PAPERS}")
    args.category = args.category or get_settings().arxiv.search_category
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9-]*(?:\.[a-zA-Z0-9]+)?", args.category):
        parser.error("--category must be a single arXiv category")
    if args.from_date and args.to_date and args.from_date > args.to_date:
        parser.error("--from-date must be on or before --to-date")

    try:
        result = asyncio.run(_run(args))
        if args.chunks_out is not None:
            chunks = result.pop("chunks")
            _write_chunks(args.chunks_out, chunks)
            result["chunks_written"] = len(chunks)
        print(json.dumps(result, indent=2))
    except (PipelineException, OSError) as exc:
        print(f"Ingestion failed: {exc}", file=sys.stderr)
        return 1
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
