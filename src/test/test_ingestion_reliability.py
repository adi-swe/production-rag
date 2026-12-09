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


@pytest.mark.asyncio
async def test_ingestion_retries_failed_papers_and_skips_successes_after_restart(session, tmp_path):
    from src.schemas.pdf_parser.models import ParserType, PdfContent

    successful = paper("2401.00001v1")
    failed_download = paper("2401.00002v1")
    failed_parse = paper("2401.00003v1")
    papers = [successful, failed_download, failed_parse]
    pdf_paths = {item.arxiv_id: tmp_path / f"{item.arxiv_id}.pdf" for item in papers}
    content = PdfContent(raw_text="Parsed paper", parser_used=ParserType.DOCLING)

    async def download_first(item, force):
        if item == failed_download:
            raise PDFDownloadException("request failed")
        return pdf_paths[item.arxiv_id]

    async def parse_first(path):
        return None if path == pdf_paths[failed_parse.arxiv_id] else content

    service = IngestionPipeline(
        SimpleNamespace(
            pdf_cache_dir=tmp_path,
            fetch_papers=AsyncMock(return_value=papers),
            download_pdf=AsyncMock(side_effect=download_first),
        ),
        SimpleNamespace(parse_pdf=AsyncMock(side_effect=parse_first)),
    )
    first = await service.fetch_and_process_papers(db_session=session)
    assert first["papers_stored"] == 3
    assert first["pdfs_downloaded"] == 2
    assert first["pdfs_parsed"] == 1
    assert len(first["errors"]) == 2

    repo = PaperRepository(session)
    assert repo.get_by_arxiv_id(successful.arxiv_id).processing_stage == "parsed"
    assert repo.get_by_arxiv_id(failed_download.arxiv_id).processing_error.startswith("Download failed")
    failed_row = repo.get_by_arxiv_id(failed_parse.arxiv_id)
    assert failed_row.processing_stage == "failed"
    assert failed_row.processing_error.startswith("Parse failed")
    assert failed_row.pdf_path == str(pdf_paths[failed_parse.arxiv_id])
    assert failed_row.abstract == failed_parse.abstract
    session.rollback()

    async def download_retry(item, force):
        return pdf_paths[item.arxiv_id]

    retry = IngestionPipeline(
        SimpleNamespace(
            pdf_cache_dir=tmp_path,
            fetch_papers=AsyncMock(return_value=papers),
            download_pdf=AsyncMock(side_effect=download_retry),
        ),
        SimpleNamespace(parse_pdf=AsyncMock(return_value=content)),
    )
    with Session(session.get_bind()) as restarted_session:
        second = await retry.fetch_and_process_papers(db_session=restarted_session)
        assert second["pdfs_skipped"] == 1
        assert second["pdfs_parsed"] == 2
        assert second["errors"] == []
        assert {call.args[0].arxiv_id for call in retry.arxiv_client.download_pdf.await_args_list} == {
            failed_download.arxiv_id, failed_parse.arxiv_id,
        }
        restarted_repo = PaperRepository(restarted_session)
        assert restarted_repo.get_count() == 3
        assert all(row.processing_stage == "parsed" and row.processing_error is None
                   for row in restarted_repo.get_all())


@pytest.mark.asyncio
async def test_completed_paper_is_committed_before_slow_batch_item_finishes(session, tmp_path):
    import asyncio
    from src.schemas.pdf_parser.models import ParserType, PdfContent

    fast, slow = paper("2401.00001v1"), paper("2401.00002v1")
    slow_started = asyncio.Event()
    cancellation_seen = asyncio.Event()

    async def download(item, force):
        if item == slow:
            slow_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancellation_seen.set()
        return tmp_path / "paper.pdf"

    service = IngestionPipeline(
        SimpleNamespace(
            pdf_cache_dir=tmp_path, fetch_papers=AsyncMock(return_value=[fast, slow]),
            download_pdf=AsyncMock(side_effect=download),
        ),
        SimpleNamespace(parse_pdf=AsyncMock(return_value=PdfContent(
            raw_text="Completed", parser_used=ParserType.DOCLING,
        ))),
    )
    ingest = asyncio.create_task(service.fetch_and_process_papers(db_session=session))
    try:
        async with asyncio.timeout(3):
            await slow_started.wait()
            while True:
                with Session(session.get_bind()) as observer:
                    saved = PaperRepository(observer).get_by_arxiv_id(fast.arxiv_id)
                    if saved is not None:
                        assert saved.processing_stage == "parsed"
                        break
                await asyncio.sleep(0)
    finally:
        ingest.cancel()
        with pytest.raises(asyncio.CancelledError):
            await ingest
    assert cancellation_seen.is_set()


def test_late_failure_preserves_successful_processing_state(session):
    metadata = paper().model_dump()
    repo = PaperRepository(session)
    repo.upsert(PaperCreate(**metadata, raw_text="Saved", pdf_processed=True, pdf_path="original.pdf"))
    saved = repo.upsert(PaperCreate(
        **metadata, processing_stage="failed", processing_error="Late failure", pdf_path="retry.pdf",
    ))
    assert saved.pdf_processed and saved.raw_text == "Saved"
    assert saved.processing_stage == "parsed" and saved.processing_error is None
    assert saved.pdf_path == "original.pdf"


@pytest.mark.asyncio
async def test_versioned_pdf_cache_preserves_chunk_provenance(session, tmp_path):
    from src.schemas.pdf_parser.models import ParserType, PdfContent
    from src.services.arxiv.client import PaperFeed

    record = paper()
    feed = PaperFeed()
    feed.append(record)
    feed.errors.append("Malformed arXiv metadata entry 2")
    client = SimpleNamespace(
        pdf_cache_dir=tmp_path, fetch_papers=AsyncMock(return_value=feed),
        download_pdf=AsyncMock(return_value=tmp_path / "fixture.pdf"),
    )
    parser = SimpleNamespace(
        cache_version="fixture:1",
        parse_pdf=AsyncMock(return_value=PdfContent(raw_text="PDF body", parser_used=ParserType.DOCLING)),
    )
    service = IngestionPipeline(client, parser)
    first = await service.fetch_and_process_papers(include_chunks=True, db_session=session)
    second = await service.fetch_and_process_papers(include_chunks=True, db_session=session)
    assert first["errors"] == feed.errors and first["papers_stored"] == 1
    assert second["pdfs_skipped"] == 1
    parser.parse_pdf.assert_awaited_once()
    assert first["chunks"] == second["chunks"]
    pdf_chunk, = second["chunks"]
    assert pdf_chunk["metadata"]["content_kind"] == "pdf"
    assert pdf_chunk["metadata"]["parser_version"] == "fixture:1"
    assert pdf_chunk["document_id"] == record.arxiv_id
    assert pdf_chunk["source"] == f"https://arxiv.org/abs/{record.arxiv_id}"

    parser.cache_version = "fixture:2"
    parser.parse_pdf.return_value = None
    failed = await service.fetch_and_process_papers(include_chunks=True, db_session=session)
    assert failed["pdfs_skipped"] == 0
    assert parser.parse_pdf.await_count == 2
    abstract_chunk, = failed["chunks"]
    assert abstract_chunk["metadata"]["content_kind"] == "abstract"
    assert abstract_chunk["text"] == record.abstract
    saved = PaperRepository(session).get_by_arxiv_id(record.arxiv_id)
    assert saved is not None
    assert str(saved.raw_text) == "PDF body"
    parser_metadata = getattr(saved, "parser_metadata")
    assert parser_metadata["parser_version"] == "fixture:1"
