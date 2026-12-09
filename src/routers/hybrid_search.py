import logging

from fastapi import APIRouter, HTTPException, Request
from opensearchpy import NotFoundError, OpenSearchException

from src.schemas.api.search import HybridSearchRequest, SearchHit, SearchResponse

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/hybrid-search", tags=["search"])


@router.post("/", response_model=SearchResponse, responses={503: {"description": "OpenSearch unavailable"}})
def hybrid_search(selection: HybridSearchRequest, request: Request) -> SearchResponse:
    """Search the arXiv chunk index with BM25."""
    client = request.app.state.opensearch_client
    try:
        results = client.search_papers(
            query=selection.query,
            size=selection.size,
            from_=selection.from_,
            categories=selection.categories,
            latest=selection.latest_papers,
        )
    except NotFoundError as exc:
        if exc.error != "index_not_found_exception":
            raise HTTPException(status_code=503, detail="Search service is unavailable") from exc
        # The API can start before its first indexing run.
        results = {"total": 0, "hits": []}
    except OpenSearchException as exc:
        logger.warning("OpenSearch request failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Search service is unavailable") from exc

    hits = []
    for hit in results["hits"]:
        metadata = hit.get("metadata") or {}
        hits.append(SearchHit.model_validate({
            **hit,
            "source_url": metadata.get("source_url") or hit.get("source"),
            "content_kind": metadata.get("content_kind"),
            "offset_basis": metadata.get("offset_basis"),
        }))
    return SearchResponse(
        query=selection.query,
        total=results["total"],
        hits=hits,
        size=selection.size,
        from_=selection.from_,
    )
