"""Rebuild the BM25 index from a consistent view of PostgreSQL."""

import logging
import re
from collections.abc import Iterator
from itertools import batched
from uuid import uuid4

from opensearchpy import NotFoundError, OpenSearchException
from opensearchpy.client.indices import IndicesClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from src.models.paper import Paper
from src.schemas.arxiv.paper import ArxivPaper
from src.services.ingestion.pipeline import IngestionPipeline
from src.services.processing.chunker import ChunkManager

from .client import OpenSearchClient

logger = logging.getLogger(__name__)
BATCH_SIZE = 100


def _chunks(session: Session) -> Iterator[dict]:
    manager = ChunkManager()
    papers = session.scalars(select(Paper).order_by(Paper.arxiv_id).execution_options(yield_per=BATCH_SIZE))
    for row in papers:
        paper = ArxivPaper(
            arxiv_id=row.arxiv_id, title=row.title, abstract=row.abstract, authors=row.authors,
            categories=row.categories, published_date=row.published_date.isoformat(), pdf_url=row.pdf_url,
        )
        raw_text = row.raw_text if row.pdf_processed else None
        parser_version = (row.parser_metadata or {}).get("parser_version")
        for chunk in IngestionPipeline.prepare_chunks(manager, paper, raw_text, parser_version):
            yield {"chunk_data": chunk.to_dict()}


def _replacement_actions(indices: IndicesClient, alias: str, candidate: str) -> list[dict]:
    try:
        current = indices.get_alias(index=alias)
    except NotFoundError:
        current = {}

    actions = []
    for concrete, entry in current.items():
        aliases = entry["aliases"]
        if concrete == alias:
            if aliases:
                raise ValueError(f"Cannot replace {alias} while other aliases point to it")
            actions.append({"remove_index": {"index": concrete}})
        elif set(aliases) == {alias} and re.fullmatch(rf"{re.escape(alias)}-rebuild-[0-9a-f]{{12}}", concrete):
            actions.append({"remove_index": {"index": concrete}})
        else:
            actions.append({"remove": {"index": concrete, "alias": alias, "must_exist": True}})
    actions.append({"add": {"index": candidate, "alias": alias, "is_write_index": True}})
    return actions


def rebuild_chunk_index(client: OpenSearchClient, session: Session, *, allow_empty: bool = False) -> dict:
    """Publish a complete replacement only after every chunk can be searched."""
    alias = client.index_name
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,199}", alias):
        raise ValueError("Rebuilding requires a literal lowercase OpenSearch index name of at most 200 characters")
    candidate = f"{alias}-rebuild-{uuid4().hex[:12]}"
    indices = client.client.indices
    created = False
    promotion_attempted = False
    try:
        with session.begin():
            session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            acquired = session.scalar(
                text("SELECT pg_try_advisory_xact_lock(hashtextextended(:name, 0))"), {"name": alias}
            )
            if not acquired:
                raise ValueError(f"A rebuild of {alias} is already in progress")

            created = client.ensure_chunk_index(index=candidate)
            if not created:
                raise ValueError(f"Expected a fresh staging index: {candidate}")
            total = 0
            for batch in batched(_chunks(session), BATCH_SIZE):
                result = client.bulk_index_chunks(batch, index=candidate, refresh=False)
                if result != {"success": len(batch), "failed": 0}:
                    raise ValueError(f"Staging batch was incomplete: {result}")
                total += result["success"]
            if not total and not allow_empty:
                raise ValueError("PostgreSQL produced no chunks. Pass --allow-empty to publish an empty index.")

            indices.refresh(index=candidate)
            count = client.client.count(index=candidate)
            if count["count"] != total or count["_shards"]["failed"]:
                raise ValueError(f"Staging index count mismatch or shard failure: expected {total}, got {count}")
            actions = _replacement_actions(indices, alias, candidate)
            promotion_attempted = True
            response = indices.update_aliases(body={"actions": actions})
            if not response.get("acknowledged"):
                raise ValueError(f"OpenSearch did not acknowledge publication of {candidate}")
    finally:
        # A failed or timed-out alias request may already have published this index.
        if created and not promotion_attempted:
            try:
                indices.delete(index=candidate)
            except OpenSearchException:
                logger.exception("Could not remove staging index %s", candidate)
    return {"success": total, "failed": 0, "alias": alias, "index": candidate}
