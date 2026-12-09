from unittest.mock import patch

from src.config import Settings
from src.services.opensearch.client import OpenSearchClient


def test_https_client_verifies_certificates_and_uses_configured_ca():
    settings = Settings(opensearch={"ca_certs": "/etc/ssl/private-ca.pem"})
    with patch("src.services.opensearch.client.OpenSearch") as transport:
        OpenSearchClient("https://search.example", settings)
    transport.assert_called_once_with(
        hosts=["https://search.example"], use_ssl=True, verify_certs=True,
        ca_certs="/etc/ssl/private-ca.pem",
    )


def test_native_hybrid_request_preserves_pagination_filters_and_total():
    settings = Settings()
    with patch("src.services.opensearch.client.OpenSearch"):
        client = OpenSearchClient("http://localhost:9200", settings)
    client.client.search.return_value = {"hits": {
        "total": {"value": 20},
        "hits": [{"_source": {}, "_id": "test", "_score": 0.01}],
    }}
    results = client.search_unified(
        "retrieval", [0.1, 0.2], size=5, from_=5, categories=["cs.AI"], latest=True, min_score=0.1,
    )
    body = client.client.search.call_args.kwargs["body"]
    assert body["from"] == 5
    assert body["sort"][0] == {"published_date": {"order": "desc"}}
    for query in body["query"]["hybrid"]["queries"]:
        assert {"terms": {"categories": ["cs.AI"]}} in query["bool"]["filter"]
    assert results == {"total": 20, "hits": []}
