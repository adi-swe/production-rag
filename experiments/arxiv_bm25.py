"""Compare abstract-only and full-text BM25 on a fixed set of arXiv papers.

Use local PostgreSQL and OpenSearch, with host addresses in .env. The experiment
uses its own PostgreSQL schema and OpenSearch indexes and deletes them at exit.
"""

import asyncio
import json
from pathlib import Path
from statistics import median
from time import perf_counter
from urllib.parse import urlencode
from uuid import uuid4

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

from src.config import get_settings
from src.models.paper import Paper
from src.services.arxiv.client import ArxivClient
from src.services.ingestion.pipeline import make_ingestion_pipeline
from src.services.opensearch.client import OpenSearchClient
from src.services.pdf_parser.factory import make_pdf_parser_service

POOL_SIZE = 50
K = 5
TRIALS = 3
MODES = ("abstracts", "pdf_with_fallback")


class PinnedArxivClient(ArxivClient):
    """Fetch each pinned paper version once and reuse the exact selection."""

    def __init__(self, settings, ids):
        super().__init__(settings)
        self.ids = ids
        self.papers = None

    async def fetch_papers(self, *, max_results=None, **_):
        if max_results != len(self.ids):
            raise ValueError("The benchmark expects the entire pinned selection")
        if self.papers is None:
            query = urlencode({"id_list": ",".join(self.ids), "max_results": len(self.ids)})
            feed = self._parse_response(await self._fetch_xml(f"{self.base_url}?{query}"))
            papers = {paper.arxiv_id: paper for paper in feed}
            if feed.errors or set(papers) != set(self.ids):
                raise ValueError("arXiv did not return every pinned paper version")
            self.papers = [papers[identity] for identity in self.ids]
        return self.papers


async def build_corpora(settings, ids, suffix):
    if make_url(settings.postgres_database_url).host not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("Use a local PostgreSQL host for this experiment")
    schema = f"bm25_exp_{suffix}"
    engine = create_engine(settings.postgres_database_url)
    created = False
    try:
        with engine.begin() as connection:
            connection.execute(CreateSchema(schema))
        created = True
        isolated = engine.execution_options(schema_translate_map={None: schema})
        Paper.__table__.create(isolated)
        pipeline = make_ingestion_pipeline(PinnedArxivClient(settings.arxiv, ids), make_pdf_parser_service())
        corpora = {}
        for mode in MODES:
            with Session(isolated) as session:
                result = await pipeline.fetch_and_process_papers(
                    max_results=len(ids),
                    process_pdfs=mode == "pdf_with_fallback",
                    db_session=session,
                    include_chunks=True,
                )
            paper_ids = {chunk["document_id"] for chunk in result["chunks"]}
            if result["papers_stored"] != len(ids) or paper_ids != set(ids):
                raise RuntimeError(f"Incomplete benchmark corpus for {mode}")
            if mode == "pdf_with_fallback" and result["pdfs_parsed"] == 0:
                raise RuntimeError("No PDFs parsed. A full-text comparison would be misleading.")
            corpora[mode] = result
        return corpora
    finally:
        try:
            if created:
                with engine.begin() as connection:
                    connection.execute(DropSchema(schema, cascade=True))
        finally:
            engine.dispose()


def evaluate(client, chunks, queries):
    documents = [{"chunk_data": chunk} for chunk in chunks]
    if client.bulk_index_chunks(documents) != {"success": len(documents), "failed": 0}:
        raise RuntimeError("Not every experimental chunk was indexed")
    details = []
    timings = []
    for query in queries:
        def search():
            return client.search_papers(query=query["query"], size=POOL_SIZE, latest=False)["hits"]

        search()
        for _ in range(TRIALS):
            start = perf_counter()
            hits = search()
            timings.append((perf_counter() - start) * 1000)
        ranked = list(dict.fromkeys(hit["arxiv_id"] for hit in hits))[:K]
        relevant = set(query["relevant"])
        ranks = [rank for rank, paper_id in enumerate(ranked, 1) if paper_id in relevant]
        details.append({
            **query,
            "returned": ranked,
            "recall": len(ranks) / len(relevant),
            "reciprocal_rank": 1 / ranks[0] if ranks else 0,
        })
    return {
        "recall_at_5": sum(row["recall"] for row in details) / len(details),
        "mrr_at_5": sum(row["reciprocal_rank"] for row in details) / len(details),
        "median_ms": round(median(timings), 2),
        "by_group": {
            group: {
                "recall_at_5": sum(row["recall"] for row in rows) / len(rows),
                "mrr_at_5": sum(row["reciprocal_rank"] for row in rows) / len(rows),
            }
            for group in sorted({row["group"] for row in details})
            if (rows := [row for row in details if row["group"] == group])
        },
        "results": details,
    }


def run():
    fixture = json.loads(Path(__file__).with_suffix(".json").read_text())
    settings = get_settings()
    suffix = uuid4().hex[:12]
    corpora = asyncio.run(build_corpora(settings, fixture["papers"], suffix))
    results = {}
    for mode, batch in corpora.items():
        local = settings.model_copy(update={
            "opensearch": settings.opensearch.model_copy(update={"index_name": f"arxiv-bm25-{mode.replace('_', '-')}-{suffix}"})
        })
        client = OpenSearchClient("http://127.0.0.1:9200", local)
        created = False
        try:
            created = client.ensure_chunk_index()
            if not created:
                raise RuntimeError("Expected a fresh benchmark index")
            results[mode] = {
                "chunks": len(batch["chunks"]),
                "pdfs_parsed": batch["pdfs_parsed"],
                "ingestion_errors": batch["errors"],
                **evaluate(client, batch["chunks"], fixture["queries"]),
            }
        finally:
            try:
                if created:
                    client.client.indices.delete(index=client.index_name)
            finally:
                client.client.close()
    return {
        "paper_count": len(fixture["papers"]), "query_count": len(fixture["queries"]),
        "top_chunk_pool": POOL_SIZE, "paper_k": K, "timed_requests_per_query": TRIALS,
        "modes": results,
    }


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
