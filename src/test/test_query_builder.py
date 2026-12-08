import pytest

from src.services.opensearch.query_builder import QueryBuilder


def test_category_filter_is_separate_from_text_scoring():
    body = QueryBuilder("retrieval", categories=["cs.AI", "cs.CL"], size=3, from_=6).build()
    assert body["size"] == 3
    assert body["from"] == 6
    assert body["query"]["bool"]["filter"] == [{"terms": {"categories": ["cs.AI", "cs.CL"]}}]
    assert body["query"]["bool"]["must"][0]["multi_match"]["query"] == "retrieval"
    assert "sort" not in body


@pytest.mark.parametrize("query", ["", "   "])
def test_empty_query_browses_latest_papers(query):
    body = QueryBuilder(query).build()
    assert body["query"]["bool"]["must"] == [{"match_all": {}}]
    assert body["sort"][0] == {"published_date": {"order": "desc"}}


def test_chunk_search_returns_provenance_but_excludes_vectors():
    body = QueryBuilder("retrieval", search_chunks=True).build()
    assert body["_source"] == {"excludes": ["embedding"]}
    assert "chunk_text" in body["highlight"]["fields"]
    assert "chunk_text^3" in body["query"]["bool"]["must"][0]["multi_match"]["fields"]


def test_latest_papers_overrides_relevance_sort():
    body = QueryBuilder("retrieval", latest_papers=True).build()
    assert body["sort"] == [{"published_date": {"order": "desc"}}, "_score"]
