import json
from unittest.mock import AsyncMock, patch

import pytest

from src.services.ingestion.__main__ import main


@pytest.mark.parametrize("args", [
    ["--limit", "21"],
    ["--category", "cs.IR OR all:query"],
    ["--from-date", "2026-03-02", "--to-date", "2026-03-01"],
])
def test_cli_rejects_unbounded_or_invalid_selection(args):
    with patch("src.services.ingestion.__main__._run", new_callable=AsyncMock) as run:
        with pytest.raises(SystemExit) as exc:
            main(args)
    assert exc.value.code == 2
    run.assert_not_called()


def test_cli_exports_fallback_chunks_and_reports_partial_failure(tmp_path, capsys):
    chunks = tmp_path / "chunks.jsonl"
    record = {"text": "Fallback abstract", "metadata": {"content_kind": "abstract"}}
    with patch("src.services.ingestion.__main__._run", new_callable=AsyncMock) as run:
        run.return_value = {"chunks": [record], "errors": ["arXiv metadata entry could not be read"]}
        assert main(["--limit", "10", "--category", "cs.IR", "--chunks-out", str(chunks)]) == 1
    assert json.loads(chunks.read_text()) == record
    assert json.loads(capsys.readouterr().out)["chunks_written"] == 1


def test_cli_runs_bounded_fixture_batch_twice(tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import httpx
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from src.db.interfaces.postgresql import Base
    from src.repositories.paper import PaperRepository
    from src.schemas.pdf_parser.models import ParserType, PdfContent

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    parser = SimpleNamespace(
        cache_version="fixture:1",
        parse_pdf=AsyncMock(return_value=PdfContent(raw_text="Fixture paper body.", parser_used=ParserType.DOCLING)),
    )

    entries = []
    for index in range(12):
        identity = f"2401.{index:05}v1"
        entries.append(f"""
            <entry><id>https://arxiv.org/abs/{identity}</id><title>Fixture {index}</title>
            <summary>Fixture abstract.</summary><published>2026-03-01T10:00:00Z</published>
            <link type="application/pdf" href="https://arxiv.org/pdf/{identity}"/></entry>
        """)
    feed = '<feed xmlns="http://www.w3.org/2005/Atom">' + "".join(entries) + "</feed>"
    attempts = []

    async def respond(request):
        if request.url.path == "/api/query":
            assert request.url.params["max_results"] == "10"
            query = request.url.params["search_query"]
            assert "cat:cs.IR" in query and "202603010000" in query and "202603022359" in query
            return httpx.Response(200, text=feed)
        attempts.append(request.url.path)
        if request.url.path.endswith("00000v1") and attempts.count(request.url.path) == 1:
            return httpx.Response(404)
        return httpx.Response(200, content=b"%PDF-fixture")

    transport = httpx.MockTransport(respond)
    async_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: async_client(transport=transport, **kwargs))
    monkeypatch.setenv("ARXIV__RATE_LIMIT_DELAY", "0")
    monkeypatch.setenv("ARXIV__DOWNLOAD_MAX_RETRIES", "1")
    monkeypatch.setenv("ARXIV__PDF_CACHE_DIR", str(tmp_path / "pdfs"))
    output = tmp_path / "chunks.jsonl"
    args = ["--limit", "10", "--category", "cs.IR", "--from-date", "2026-03-01",
            "--to-date", "2026-03-02", "--chunks-out", str(output)]

    try:
        with (
            patch("src.services.ingestion.__main__.make_pdf_parser_service", return_value=parser),
            patch("src.services.ingestion.__main__.make_database") as make_database,
        ):
            make_database.return_value.get_session.side_effect = lambda: Session(engine)
            assert main(args) == 1
            first = json.loads(capsys.readouterr().out)
            chunks = [json.loads(line) for line in output.read_text().splitlines()]
            assert {chunk["metadata"]["content_kind"] for chunk in chunks} == {"abstract", "pdf"}
            assert main(args) == 0
            second = json.loads(capsys.readouterr().out)

        assert first["papers_stored"] == 10 and first["pdfs_parsed"] == 9
        assert second["pdfs_skipped"] == 9 and second["pdfs_parsed"] == 1
        assert len(attempts) == 11 and parser.parse_pdf.await_count == 10
        with Session(engine) as session:
            repo = PaperRepository(session)
            assert repo.get_count() == 10
            assert all(row.processing_stage == "parsed" for row in repo.get_all())
    finally:
        engine.dispose()
