"""Run a synthetic BM25 pilot against local OpenSearch.

Run from the repository root with: uv run python -m experiments.bm25_pilot
"""

import json
from pathlib import Path
from statistics import median
from time import perf_counter
from uuid import uuid4

from src.config import Settings
from src.schemas.arxiv.paper import ArxivPaper
from src.services.ingestion.pipeline import IngestionPipeline
from src.services.opensearch.client import OpenSearchClient
from src.services.processing.chunker import ChunkManager

TOP_K = 3
TRIALS = 5


def run() -> dict:
    fixture = json.loads(Path(__file__).with_suffix(".json").read_text())
    index_prefix = f"bm25-pilot-{uuid4().hex[:12]}"
    client = OpenSearchClient("http://127.0.0.1:9200", Settings(opensearch={"index_name": index_prefix}))

    chunks = []
    manager = ChunkManager()
    for entry in fixture["papers"]:
        paper = ArxivPaper(
            arxiv_id=entry["id"], title=entry["title"], abstract=entry["abstract"],
            categories=[entry["category"]], authors=[], published_date="2026-01-01T00:00:00Z", pdf_url="",
        )
        chunks.extend(
            {"chunk_data": chunk.to_dict()}
        for chunk in IngestionPipeline.prepare_chunks(manager, paper, None, None)
        )

    client.ensure_chunk_index()
    try:
        index_counts = []
        for _ in range(2):
            indexed = client.bulk_index_chunks(chunks)
            if indexed != {"success": len(chunks), "failed": 0}:
                raise RuntimeError(f"Pilot indexing failed: {indexed}")
            index_counts.append(client.client.count(index=client.index_name)["count"])
        if index_counts != [len(chunks)] * 2:
            raise RuntimeError(f"Unexpected document counts: {index_counts}")

        results = []
        timings = []
        for query in fixture["queries"]:
            category = query.get("category")
            search = {
                "query": query["query"], "size": TOP_K, "latest": False,
                "categories": [category] if category else None,
            }
            client.search_papers(**search)  # Warm up this query before measuring.
            elapsed = []
            for _ in range(TRIALS):
                start = perf_counter()
                hits = client.search_papers(**search)["hits"]
                elapsed.append((perf_counter() - start) * 1000)
            timings.extend(elapsed)

            for hit in hits:
                if category and category not in hit["categories"]:
                    raise RuntimeError(f"Result outside category {category}: {hit['arxiv_id']}")
                if not hit["source"] or hit["start_char"] >= hit["end_char"]:
                    raise RuntimeError(f"Missing chunk provenance: {hit['arxiv_id']}")
            ids = [hit["arxiv_id"] for hit in hits]
            relevant = set(query["relevant"])
            if not relevant and ids:
                raise RuntimeError(f"Expected no hits for category control: {ids}")
            positions = [position for position, identity in enumerate(ids, 1) if identity in relevant]
            results.append({
                **query,
                "returned": ids,
                "recall_at_3": len(relevant.intersection(ids)) / len(relevant) if relevant else None,
                "reciprocal_rank_at_3": (1 / positions[0] if positions else 0) if relevant else None,
                "median_ms": round(median(elapsed), 2),
            })

        scored = [q for q in results if q["relevant"]]
        return {
            "fixture": "Synthetic abstracts, one chunk per paper",
            "papers": len(fixture["papers"]),
            "chunks_first_pass": index_counts[0],
            "chunks_second_pass": index_counts[1],
            "runs_per_query": TRIALS,
            "scored_queries": len(scored),
            "mean_recall_at_3": sum(q["recall_at_3"] for q in scored) / len(scored),
            "mean_reciprocal_rank_at_3": sum(q["reciprocal_rank_at_3"] for q in scored) / len(scored),
            "median_request_ms": round(median(timings), 2),
            "results": results,
        }
    finally:
        client.client.indices.delete(index=client.index_name)
        client.client.close()


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
