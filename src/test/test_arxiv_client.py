from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from src.config import ArxivSettings
from src.exceptions import ArxivAPIException, ArxivAPITimeoutError, ArxivParseError
from src.services.arxiv.client import ArxivClient


@pytest.fixture
def client(tmp_path):
    return ArxivClient(ArxivSettings(
        _env_file=None, pdf_cache_dir=str(tmp_path / "pdfs"),
        rate_limit_delay=0, download_retry_delay_base=0, search_category="cs.AI",
    ))


@pytest.fixture
def feed():
    return (Path(__file__).parent / "fixtures" / "arxiv_feed.xml").read_text()


@pytest.mark.asyncio
async def test_fetch_parses_metadata_and_builds_bounded_date_query(client, feed):
    response = httpx.Response(200, text=feed, request=httpx.Request("GET", client.base_url))
    with patch("src.services.arxiv.client.httpx.AsyncClient") as factory:
        transport = factory.return_value.__aenter__.return_value
        transport.get = AsyncMock(return_value=response)
        papers = await client.fetch_papers(max_results=3000, start=5, from_date="20260801", to_date="20260802")
    params = parse_qs(urlparse(transport.get.call_args.args[0]).query)
    assert params["max_results"] == ["2000"]
    assert params["start"] == ["5"]
    assert "202608010000" in params["search_query"][0]
    assert "202608022359" in params["search_query"][0]
    assert "cat:cs.AI" in params["search_query"][0]
    assert len(papers) == 1
    paper = papers[0]
    assert paper.arxiv_id == "2401.00001v2"
    assert " ".join(paper.title.split()) == "Retrieval for scientific papers"
    assert paper.authors == ["Alice Author", "Bob Author"]
    assert paper.categories == ["cs.AI", "cs.CL"]
    assert paper.pdf_url == "https://arxiv.org/pdf/2401.00001v2"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 500])
async def test_http_failures_raise_domain_exception(client, status):
    response = httpx.Response(status, request=httpx.Request("GET", client.base_url))
    with patch("src.services.arxiv.client.httpx.AsyncClient") as factory:
        factory.return_value.__aenter__.return_value.get = AsyncMock(return_value=response)
        with pytest.raises(ArxivAPIException, match=str(status)):
            await client.fetch_papers()


@pytest.mark.asyncio
async def test_timeout_raises_domain_timeout(client):
    with patch("src.services.arxiv.client.httpx.AsyncClient") as factory:
        factory.return_value.__aenter__.return_value.get = AsyncMock(side_effect=httpx.ReadTimeout("timed out"))
        with pytest.raises(ArxivAPITimeoutError):
            await client.fetch_papers()


def test_malformed_xml_raises_parse_error(client):
    with pytest.raises(ArxivParseError):
        client._parse_response("<feed>")


def test_entry_without_identity_is_skipped(client, feed):
    broken_entry = "<entry><title>Missing ID</title></entry>"
    feed = feed.replace("</feed>", broken_entry + "</feed>")
    assert len(client._parse_response(feed)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("method, args", [
    ("fetch_papers", ()),
    ("fetch_papers_with_query", ("cat:cs.AI",)),
    ("fetch_paper_by_id", ("2401.00001",)),
])
async def test_public_fetch_preserves_parse_error_and_uses_configured_timeout(client, method, args):
    response = httpx.Response(200, text="<feed>", request=httpx.Request("GET", client.base_url))
    with patch("src.services.arxiv.client.httpx.AsyncClient") as factory:
        factory.return_value.__aenter__.return_value.get = AsyncMock(return_value=response)
        with pytest.raises(ArxivParseError):
            await getattr(client, method)(*args)
        factory.assert_called_once_with(timeout=client.timeout_seconds)


@pytest.mark.asyncio
async def test_api_and_pdf_requests_share_the_same_rate_limit(tmp_path, monkeypatch, feed):
    import asyncio
    from time import monotonic

    interval = 0.025
    client = ArxivClient(ArxivSettings(
        _env_file=None, pdf_cache_dir=str(tmp_path), rate_limit_delay=interval,
    ))
    request_times = []

    async def respond(request):
        request_times.append(monotonic())
        if request.url.path == "/api/query":
            return httpx.Response(200, text=feed)
        return httpx.Response(200, content=b"%PDF-fixture")

    transport = httpx.MockTransport(respond)
    async_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: async_client(transport=transport, **kwargs))
    await asyncio.gather(
        client.fetch_papers(),
        client._download_with_retry("https://arxiv.org/pdf/1", tmp_path / "1.pdf"),
        client._download_with_retry("https://arxiv.org/pdf/2", tmp_path / "2.pdf"),
    )
    assert len(request_times) == 3
    assert all(next_ - previous >= interval - 0.002 for previous, next_ in zip(request_times, request_times[1:]))


def test_feed_reports_malformed_entries_and_short_pages(client, feed):
    partial = feed.replace(
        "</feed>",
        """<opensearch:totalResults xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">4</opensearch:totalResults>
        <entry><title>Malformed fixture</title></entry></feed>""",
    )
    papers = client._parse_response(partial, limit=3)
    assert len(papers) == 1
    assert papers.errors == [
        "Incomplete arXiv page: received 2 of 3 entries",
        "Malformed arXiv metadata entry 2",
    ]


@pytest.mark.asyncio
async def test_fetch_retries_transient_error_but_not_invalid_request(client, feed):
    transient = httpx.Response(503, request=httpx.Request("GET", client.base_url))
    invalid = httpx.Response(400, request=httpx.Request("GET", client.base_url))
    ok = httpx.Response(200, text=feed, request=httpx.Request("GET", client.base_url))
    with patch("src.services.arxiv.client.httpx.AsyncClient") as factory:
        get = factory.return_value.__aenter__.return_value.get = AsyncMock(side_effect=[transient, ok])
        assert len(await client.fetch_papers()) == 1
        assert get.await_count == 2

        get.reset_mock()
        get.side_effect = [invalid, ok]
        with pytest.raises(ArxivAPIException, match="400"):
            await client.fetch_papers()
        assert get.await_count == 1
