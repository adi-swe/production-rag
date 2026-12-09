from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from src.db.interfaces.postgresql import Base
from src.exceptions import PDFDownloadException
from src.models.paper import Paper
from src.schemas.arxiv.paper import ArxivPaper, PaperCreate
from src.repositories.paper import PaperRepository
from src.services.ingestion.pipeline import IngestionPipeline


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def paper(identity="2401.00001v1", title="Paper"):
    return ArxivPaper(arxiv_id=identity, title=title, authors=["Author"],
                      abstract="Abstract", categories=["cs.AI"],
                      published_date="2026-01-01T00:00:00Z", pdf_url="https://arxiv.org/pdf/test")


def pipeline(tmp_path):
    return IngestionPipeline(SimpleNamespace(pdf_cache_dir=tmp_path), None)


def test_metadata_rerun_preserves_successful_pdf(session, tmp_path):
    metadata = paper()
    PaperRepository(session).create(PaperCreate(
        **metadata.model_dump(), raw_text="Successful full text", pdf_processed=True,
        parser_used="docling", parser_metadata={"version": "1"},
    ))
    service = pipeline(tmp_path)
    assert service._store_papers_to_db([metadata], {}, session) == 1
    saved = PaperRepository(session).get_by_arxiv_id(metadata.arxiv_id)
    assert saved.pdf_processed is True
    assert saved.raw_text == "Successful full text"
    assert saved.parser_metadata == {"version": "1"}
    assert PaperRepository(session).get_count() == 1


def test_failed_commit_does_not_lose_counts_or_poison_next_paper(session, tmp_path):
    session.execute(text("""CREATE TRIGGER reject_bad BEFORE INSERT ON papers
        WHEN NEW.title = 'Bad' BEGIN SELECT RAISE(ABORT, 'rejected'); END"""))
    session.commit()
    papers = [paper("1"), paper("2", "Bad"), paper("3")]
    errors = []
    count = pipeline(tmp_path)._store_papers_to_db(papers, {}, session, errors)
    assert count == 2
    assert PaperRepository(session).get_count() == 2
    assert len(errors) == 1 and "2" in errors[0]


class BrokenStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b"%PDF-partial"
        raise httpx.ReadError("connection lost")


@pytest.mark.asyncio
@pytest.mark.parametrize("existing", [False, True])
async def test_failed_download_preserves_cache_and_cleans_temporary_files(tmp_path, existing):
    from src.config import ArxivSettings
    from src.services.arxiv.client import ArxivClient
    client = ArxivClient(ArxivSettings(_env_file=None, pdf_cache_dir=str(tmp_path),
                                     rate_limit_delay=0, download_max_retries=1))
    destination = tmp_path / "paper.pdf"
    if existing:
        destination.write_bytes(b"old complete PDF")
    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=BrokenStream()))
    real_client = httpx.AsyncClient
    with patch("src.services.arxiv.client.httpx.AsyncClient",
               side_effect=lambda **kwargs: real_client(transport=transport, **kwargs)):
        with pytest.raises(PDFDownloadException):
            await client._download_with_retry("https://arxiv.org/pdf/test", destination)
    assert list(tmp_path.glob("*.part")) == []
    assert destination.read_bytes() == b"old complete PDF" if existing else not destination.exists()


@pytest.mark.asyncio
async def test_successful_download_publishes_only_after_stream_completes(tmp_path):
    from src.config import ArxivSettings
    from src.services.arxiv.client import ArxivClient
    destination = tmp_path / "paper.pdf"
    destination.write_bytes(b"old")

    class SuccessfulStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"%PDF-"
            assert destination.read_bytes() == b"old"
            yield b"complete"

    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=SuccessfulStream()))
    real_client = httpx.AsyncClient
    client = ArxivClient(ArxivSettings(_env_file=None, pdf_cache_dir=str(tmp_path), rate_limit_delay=0))
    with patch("src.services.arxiv.client.httpx.AsyncClient",
               side_effect=lambda **kwargs: real_client(transport=transport, **kwargs)):
        assert await client._download_with_retry("https://arxiv.org/pdf/test", destination)
    assert destination.read_bytes() == b"%PDF-complete"
    assert list(tmp_path.glob("*.part")) == []


def test_metadata_only_new_paper_starts_unprocessed(session, tmp_path):
    assert pipeline(tmp_path)._store_papers_to_db([paper()], {}, session) == 1
    saved = PaperRepository(session).get_by_arxiv_id(paper().arxiv_id)
    assert saved.pdf_processed is False
    assert saved.raw_text is None


@pytest.mark.asyncio
async def test_storage_errors_are_returned_in_pipeline_summary(session, tmp_path):
    session.execute(text("""CREATE TRIGGER reject_all BEFORE INSERT ON papers
        BEGIN SELECT RAISE(ABORT, 'rejected'); END"""))
    session.commit()
    service = pipeline(tmp_path)
    service.arxiv_client.fetch_papers = AsyncMock(return_value=[paper()])
    result = await service.fetch_and_process_papers(process_pdfs=False, db_session=session)
    assert result["papers_fetched"] == 1
    assert result["papers_stored"] == 0
    assert len(result["errors"]) == 1
    assert paper().arxiv_id in result["errors"][0]


@pytest.mark.asyncio
async def test_cancelled_download_cleans_temporary_file(tmp_path):
    import asyncio
    from src.config import ArxivSettings
    from src.services.arxiv.client import ArxivClient

    class CancelledStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"partial"
            raise asyncio.CancelledError()

    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=CancelledStream()))
    real_client = httpx.AsyncClient
    client = ArxivClient(ArxivSettings(_env_file=None, pdf_cache_dir=str(tmp_path), rate_limit_delay=0))
    with patch("src.services.arxiv.client.httpx.AsyncClient",
               side_effect=lambda **kwargs: real_client(transport=transport, **kwargs)):
        with pytest.raises(asyncio.CancelledError):
            await client._download_with_retry("https://arxiv.org/pdf/test", tmp_path / "paper.pdf")
    assert list(tmp_path.iterdir()) == []


def test_parsed_references_and_pdf_path_are_persisted(session, tmp_path):
    from src.schemas.pdf_parser.models import ArxivMetadata, ParsedPaper, ParserType, PdfContent

    metadata = paper()
    parsed = ParsedPaper(
        arxiv_metadata=ArxivMetadata(**metadata.model_dump()),
        pdf_content=PdfContent(
            raw_text="Text", references=["Retrieved reference"], parser_used=ParserType.DOCLING,
        ),
        pdf_path=str(tmp_path / "paper.pdf"),
    )
    service = pipeline(tmp_path)
    assert service._store_papers_to_db([metadata], {metadata.arxiv_id: parsed}, session) == 1
    saved = PaperRepository(session).get_by_arxiv_id(metadata.arxiv_id)
    assert saved.references == ["Retrieved reference"]
    assert saved.pdf_path == parsed.pdf_path
