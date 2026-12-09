"""Unified OpenSearch client supporting both simple BM25 and hybrid search."""

import logging
from collections.abc import Sequence
from copy import deepcopy
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlsplit

from opensearchpy import NotFoundError, OpenSearch
from src.config import Settings

from .index_config_hybrid import ARXIV_PAPERS_CHUNKS_MAPPING, HYBRID_RRF_PIPELINE
from .query_builder import QueryBuilder

logger = logging.getLogger(__name__)


class OpenSearchClient:
    """OpenSearch client supporting BM25 and hybrid search with native RRF."""

    def __init__(self, host: str, settings: Settings):
        self.host = host
        self.settings = settings
        self.index_name = f"{settings.opensearch.index_name}-{settings.opensearch.chunk_index_suffix}"

        self.client = OpenSearch(
            hosts=[host],
            use_ssl=urlsplit(host).scheme == "https",
            verify_certs=True,
            ca_certs=settings.opensearch.ca_certs,
        )

        logger.info("OpenSearch client initialized")

    def health_check(self) -> bool:
        """Check if OpenSearch cluster is healthy."""
        try:
            health = self.client.cluster.health()
            return health["status"] in ["green", "yellow"]
        except Exception as e:
            logger.error(f"Health check failed: {e}")
            return False

    def get_index_stats(self) -> Dict[str, Any]:
        """Get statistics for the hybrid index."""
        try:
            if not self.client.indices.exists(index=self.index_name):
                return {"index_name": self.index_name, "exists": False, "document_count": 0}

            stats_response = self.client.indices.stats(index=self.index_name)
            index_stats = stats_response["_all"]["total"]

            return {
                "index_name": self.index_name,
                "exists": True,
                "document_count": index_stats["docs"]["count"],
                "deleted_count": index_stats["docs"]["deleted"],
                "size_in_bytes": index_stats["store"]["size_in_bytes"],
            }

        except Exception as e:
            logger.error(f"Error getting index stats: {e}")
            return {"index_name": self.index_name, "exists": False, "document_count": 0, "error": str(e)}

    def setup_indices(self, force: bool = False) -> Dict[str, bool]:
        """Setup the hybrid search index and RRF pipeline."""
        results = {}
        results["hybrid_index"] = self._create_hybrid_index(force)
        results["rrf_pipeline"] = self._create_rrf_pipeline(force)
        return results

    def ensure_chunk_index(self, *, index: str | None = None) -> bool:
        """Create the shared chunk index without configuring a hybrid search pipeline."""
        return self._create_hybrid_index(index=index)

    def _create_hybrid_index(self, force: bool = False, *, index: str | None = None) -> bool:
        """Create hybrid index for all search types (BM25, vector, hybrid).

        :param force: If True, recreate index even if it exists
        :returns: True if created, False if already exists
        """
        index_name = index or self.index_name
        try:
            if force and self.client.indices.exists(index=index_name):
                self.client.indices.delete(index=index_name)
                logger.info("Deleted existing hybrid index: %s", index_name)

            if not self.client.indices.exists(index=index_name):
                mapping = deepcopy(ARXIV_PAPERS_CHUNKS_MAPPING)
                vector = mapping["mappings"]["properties"]["embedding"]
                vector["dimension"] = self.settings.opensearch.vector_dimension
                space_type = self.settings.opensearch.vector_space_type
                vector["method"]["space_type"] = space_type
                mapping["settings"]["index.knn.space_type"] = space_type
                self.client.indices.create(index=index_name, body=mapping)
                logger.info("Created hybrid index: %s", index_name)
                return True

            mappings = self.client.indices.get_mapping(index=index_name)
            properties = ARXIV_PAPERS_CHUNKS_MAPPING["mappings"]["properties"]
            for concrete, mapping in mappings.items():
                existing = mapping["mappings"].get("properties", {})
                additions = {name: properties[name] for name in ("source", "metadata") if name not in existing}
                if additions:
                    self.client.indices.put_mapping(index=concrete, body={"properties": additions})
            logger.info("Hybrid index already exists: %s", index_name)
            return False

        except Exception as e:
            # Handle race condition when multiple workers start simultaneously:
            # all check exists() -> False, all try to create, only one succeeds.
            if "resource_already_exists_exception" in str(e):
                logger.info("Hybrid index already exists (created by another worker): %s", index_name)
                return False
            logger.error(f"Error creating hybrid index: {e}")
            raise

    def _create_rrf_pipeline(self, force: bool = False) -> bool:
        """Create RRF search pipeline for native hybrid search.

        :param force: If True, recreate pipeline even if it exists
        :returns: True if created, False if already exists
        """
        pipeline_id = self.settings.opensearch.rrf_pipeline_name
        path = f"/_search/pipeline/{quote(pipeline_id, safe='')}"
        try:
            self.client.transport.perform_request("GET", path)
        except NotFoundError:
            pass
        else:
            if not force:
                return False

        # PUT replaces an existing search pipeline without a deletion window.
        body = {key: value for key, value in HYBRID_RRF_PIPELINE.items() if key != "id"}
        self.client.transport.perform_request("PUT", path, body=body)
        logger.info("Configured RRF search pipeline: %s", pipeline_id)
        return True

    def search_papers(
        self, query: str, size: int = 10, from_: int = 0, categories: Optional[List[str]] = None, latest: bool = True
    ) -> Dict[str, Any]:
        """BM25 search for papers."""
        return self._search_bm25_only(query=query, size=size, from_=from_, categories=categories, latest=latest)

    def search_chunks_vector(
        self, query_embedding: List[float], size: int = 10, categories: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        """Pure vector search on chunks.

        :param query_embedding: Query embedding vector
        :param size: Number of results
        :param categories: Optional category filter
        :returns: Search results
        """
        try:
            # Build filter
            filter_clause = []
            if categories:
                filter_clause.append({"terms": {"categories": categories}})

            search_body = {
                "size": size,
                "query": {"knn": {"embedding": {"vector": query_embedding, "k": size}}},
                "_source": {"excludes": ["embedding"]},
            }

            if filter_clause:
                search_body["query"] = {"bool": {"must": [search_body["query"]], "filter": filter_clause}}

            response = self.client.search(index=self.index_name, body=search_body)

            results = {"total": response["hits"]["total"]["value"], "hits": []}

            for hit in response["hits"]["hits"]:
                chunk = hit["_source"]
                chunk["score"] = hit["_score"]
                chunk["chunk_id"] = hit["_id"]
                results["hits"].append(chunk)

            return results

        except Exception as e:
            logger.error(f"Vector search error: {e}")
            return {"total": 0, "hits": []}

    def search_unified(
        self,
        query: str,
        query_embedding: Optional[List[float]] = None,
        size: int = 10,
        from_: int = 0,
        categories: Optional[List[str]] = None,
        latest: bool = False,
        use_hybrid: bool = True,
        min_score: float = 0.0,
    ) -> Dict[str, Any]:
        """Unified search method supporting BM25, vector, and hybrid modes.

        :param query: Text query for search
        :param query_embedding: Optional embedding for vector/hybrid search
        :param size: Number of results to return
        :param from_: Offset within the configured hybrid pagination depth
        :param categories: Optional category filter
        :param latest: Sort by date instead of relevance
        :param use_hybrid: If True and embedding provided, use hybrid search
        :param min_score: Minimum score threshold
        :returns: Search results
        """
        if query_embedding and use_hybrid:
            self._validate_hybrid_page(size, from_)

        try:
            # If no embedding provided or hybrid disabled, use BM25 only
            if not query_embedding or not use_hybrid:
                return self._search_bm25_only(query=query, size=size, from_=from_, categories=categories, latest=latest)

            # Use native OpenSearch hybrid search with RRF pipeline
            return self._search_hybrid_native(
                query=query, query_embedding=query_embedding, size=size, categories=categories,
                min_score=min_score, from_=from_, latest=latest,
            )

        except Exception as e:
            logger.error(f"Unified search error: {e}")
            return {"total": 0, "hits": []}

    def _search_bm25_only(
        self, query: str, size: int, from_: int, categories: Optional[List[str]], latest: bool
    ) -> Dict[str, Any]:
        """Pure BM25 search implementation."""
        builder = QueryBuilder(
            query=query,
            size=size,
            from_=from_,
            categories=categories,
            latest_papers=latest,
            search_chunks=True,  # Enable chunk search mode
        )
        search_body = builder.build()
        search_body["sort"] = [*search_body.get("sort", ["_score"]), {"chunk_id": "asc"}]
        search_body["highlight"]["encoder"] = "html"

        response = self.client.search(index=self.index_name, body=search_body)

        results = {"total": response["hits"]["total"]["value"], "hits": []}

        for hit in response["hits"]["hits"]:
            chunk = hit["_source"]
            chunk["score"] = hit["_score"]
            chunk["chunk_id"] = hit["_id"]

            if "highlight" in hit:
                chunk["highlights"] = hit["highlight"]

            results["hits"].append(chunk)

        logger.info(f"BM25 search for '{query[:50]}...' returned {results['total']} results")
        return results

    def _validate_hybrid_page(self, size: int, from_: int) -> None:
        depth = self.settings.opensearch.hybrid_search_pagination_depth
        if size < 1 or from_ < 0 or from_ + size > depth:
            raise ValueError(f"Hybrid page must fall within the first {depth} results")

    def _search_hybrid_native(
        self,
        query: str,
        query_embedding: List[float],
        size: int,
        categories: Optional[List[str]],
        min_score: float,
        from_: int = 0,
        latest: bool = False,
    ) -> Dict[str, Any]:
        """Native OpenSearch hybrid search with RRF pipeline."""
        depth = self.settings.opensearch.hybrid_search_pagination_depth
        search_body = QueryBuilder(
            query=query, size=size, from_=from_, categories=categories,
            latest_papers=latest, search_chunks=True,
        ).build()
        if latest:
            # Hybrid field sorting cannot be combined with an explicit _score sort.
            search_body["sort"] = [{"published_date": {"order": "desc"}}, {"chunk_id": {"order": "asc"}}]
        else:
            search_body.pop("sort", None)

        # Keep candidate depth constant across pages so RRF ranks remain comparable.
        k = min(depth * self.settings.opensearch.hybrid_search_size_multiplier, 10000)
        vector_query = {"knn": {"embedding": {"vector": query_embedding, "k": k}}}
        if categories:
            vector_query = {
                "bool": {"must": [vector_query], "filter": [{"terms": {"categories": categories}}]}
            }
        search_body["query"] = {
            "hybrid": {"queries": [search_body["query"], vector_query], "pagination_depth": depth}
        }

        # Execute search with RRF pipeline
        response = self.client.search(
            index=self.index_name, body=search_body, params={"search_pipeline": self.settings.opensearch.rrf_pipeline_name}
        )

        results = {"total": response["hits"]["total"]["value"], "hits": []}

        for hit in response["hits"]["hits"]:
            if min_score > 0 and (hit["_score"] or 0) < min_score:
                continue

            chunk = hit["_source"]
            chunk["score"] = hit["_score"]
            chunk["chunk_id"] = hit["_id"]

            if "highlight" in hit:
                chunk["highlights"] = hit["highlight"]

            results["hits"].append(chunk)

        logger.info(f"Native hybrid search for '{query[:50]}...' returned {results['total']} results")
        return results

    def search_chunks_hybrid(
        self,
        query: str,
        query_embedding: List[float],
        size: int = 10,
        categories: Optional[List[str]] = None,
        min_score: float = 0.0,
    ) -> Dict[str, Any]:
        """Hybrid search combining BM25 and vector similarity using native RRF."""
        self._validate_hybrid_page(size, 0)
        return self._search_hybrid_native(
            query=query, query_embedding=query_embedding, size=size, categories=categories, min_score=min_score
        )

    @staticmethod
    def _index_document(chunk_data: Dict[str, Any], embedding: Optional[List[float]] = None) -> Dict[str, Any]:
        """Translate DocumentChunk serialization to the strict index schema."""
        document = chunk_data.copy()
        for source, target in (
            ("document_id", "arxiv_id"), ("text", "chunk_text"),
            ("start_idx", "start_char"), ("end_idx", "end_char"),
        ):
            if source in document:
                document.setdefault(target, document.pop(source))

        metadata = document.get("metadata") or {}
        for field in ("title", "authors", "abstract", "categories", "published_date", "section_title", "paper_id"):
            if field in metadata:
                document.setdefault(field, metadata[field])
        if "chunk_text" in document:
            document.setdefault("chunk_word_count", len(document["chunk_text"].split()))
        if embedding is not None:
            document["embedding"] = embedding
        return document

    def index_chunk(self, chunk_data: Dict[str, Any], embedding: Optional[List[float]] = None) -> bool:
        """Index a single chunk with an optional embedding.

        :param chunk_data: Chunk data dictionary
        :param embedding: Optional vector for semantic search
        :returns: True if successful
        """
        try:
            document = self._index_document(chunk_data, embedding)
            chunk_id = document.get("chunk_id")
            response = self.client.index(
                index=self.index_name, body=document,
                id=chunk_id if isinstance(chunk_id, str) and chunk_id else None, refresh=True,
            )

            return response["result"] in ["created", "updated"]

        except Exception as e:
            logger.error(f"Error indexing chunk: {e}")
            return False

    def bulk_index_chunks(
        self, chunks: Sequence[Dict[str, Any]], *, index: str | None = None, refresh: bool = True
    ) -> Dict[str, int]:
        """Bulk index multiple chunks with optional embeddings.

        :param chunks: List of dicts with 'chunk_data' and optional 'embedding'
        :returns: Statistics
        """
        from opensearchpy import helpers

        try:
            actions = []
            for chunk in chunks:
                document = self._index_document(chunk["chunk_data"], chunk.get("embedding"))
                action = {"_index": index or self.index_name, "_source": document}
                chunk_id = document.get("chunk_id")
                if isinstance(chunk_id, str) and chunk_id:
                    action["_id"] = chunk_id
                actions.append(action)

            success, failed = helpers.bulk(self.client, actions, refresh=refresh, raise_on_error=False)

            logger.info(f"Bulk indexed {success} chunks, {len(failed)} failed")
            return {"success": success, "failed": len(failed)}

        except Exception as e:
            logger.error(f"Bulk chunk indexing error: {e}")
            raise

    def delete_paper_chunks(self, arxiv_id: str) -> bool:
        """Delete all chunks for a specific paper.

        :param arxiv_id: ArXiv ID of the paper
        :returns: True if deletion was successful
        """
        try:
            response = self.client.delete_by_query(
                index=self.index_name, body={"query": {"term": {"arxiv_id": arxiv_id}}}, refresh=True
            )

            deleted = response.get("deleted", 0)
            logger.info(f"Deleted {deleted} chunks for paper {arxiv_id}")
            return deleted > 0

        except Exception as e:
            logger.error(f"Error deleting chunks: {e}")
            return False

    def get_chunks_by_paper(self, arxiv_id: str) -> List[Dict[str, Any]]:
        """Get all chunks for a specific paper.

        :param arxiv_id: ArXiv ID of the paper
        :returns: List of chunks sorted by chunk_index
        """
        try:
            search_body = {
                "query": {"term": {"arxiv_id": arxiv_id}},
                "size": 1000,
                "sort": [{"chunk_index": "asc"}],
                "_source": {"excludes": ["embedding"]},
            }

            response = self.client.search(index=self.index_name, body=search_body)

            chunks = []
            for hit in response["hits"]["hits"]:
                chunk = hit["_source"]
                chunk["chunk_id"] = hit["_id"]
                chunks.append(chunk)

            return chunks

        except Exception as e:
            logger.error(f"Error getting chunks: {e}")
            return []
