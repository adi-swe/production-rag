from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient
from opensearchpy import ConnectionError, NotFoundError

from src.main import app

SEARCH_PATH = "/api/v1/hybrid-search/"


@pytest.fixture
def api():
    backend = Mock()
    with (
        patch("src.main.make_database"),
        patch("src.main.make_opensearch_client_fresh", return_value=backend),
        TestClient(app) as client,
    ):
        yield client, backend


def test_search_passes_filters_and_pagination_and_returns_paper_provenance(api):
    client, backend = api
    backend.search_papers.return_value = {
        "total": 12,
        "hits": [{
            "arxiv_id": "2401.00001v2",
            "chunk_id": "stable-id",
            "title": "Passage retrieval",
            "chunk_text": "Methods",
            "categories": ["cs.IR"],
            "start_char": 8,
            "end_char": 15,
            "source": "https://arxiv.org/abs/2401.00001v2",
            "metadata": {"content_kind": "abstract", "offset_basis": "cleaned_text"},
            "score": None,
        }],
    }
    response = client.post(SEARCH_PATH, json={
        "query": " retrieval ", "size": 2, "from": 2, "categories": ["cs.IR"], "latest_papers": True,
    })
    assert response.status_code == 200
    backend.search_papers.assert_called_once_with(
        query="retrieval", size=2, from_=2, categories=["cs.IR"], latest=True,
    )
    body = response.json()
    assert body["search_mode"] == "bm25" and body["total"] == 12 and body["from"] == 2
    hit, = body["hits"]
    assert hit["chunk_id"] == "stable-id"
    assert hit["source_url"] == "https://arxiv.org/abs/2401.00001v2"
    assert (hit["start_char"], hit["end_char"], hit["offset_basis"]) == (8, 15, "cleaned_text")
    assert hit["content_kind"] == "abstract" and hit["score"] is None


@pytest.mark.parametrize("body", [
    {"query": " "},
    {"query": "retrieval", "size": 51},
    {"query": "retrieval", "from": 1001},
    {"query": "retrieval", "categories": [""]},
])
def test_search_rejects_invalid_or_unbounded_requests(api, body):
    client, backend = api
    assert client.post(SEARCH_PATH, json=body).status_code == 422
    backend.search_papers.assert_not_called()


def test_search_is_empty_before_the_first_indexing_run(api):
    client, backend = api
    backend.search_papers.side_effect = NotFoundError(404, "index_not_found_exception", {})
    response = client.post(SEARCH_PATH, json={"query": "retrieval"})
    assert response.status_code == 200
    assert response.json()["hits"] == [] and response.json()["total"] == 0


def test_search_outage_reports_503_without_exposing_backend_details(api):
    client, backend = api
    backend.search_papers.side_effect = ConnectionError("N/A", "private host details")
    response = client.post(SEARCH_PATH, json={"query": "retrieval"})
    assert response.status_code == 503
    assert response.json() == {"detail": "Search service is unavailable"}
