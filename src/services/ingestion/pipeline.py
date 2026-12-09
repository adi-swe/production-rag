import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import quote
from typing import Any, Dict, List, Optional

from dateutil import parser as date_parser
from sqlalchemy.orm import Session
from src.config import Settings
from src.exceptions import PipelineException
from src.repositories.paper import PaperRepository
from src.schemas.arxiv.paper import ArxivPaper, PaperCreate
from src.schemas.pdf_parser.models import ArxivMetadata, ParsedPaper
from src.services.arxiv.client import ArxivClient
from src.services.pdf_parser.parser import PDFParserService
from src.services.processing.chunker import ChunkManager
from src.services.processing.document import DocumentChunk

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PdfAttempt:
    path: Path | None = None
    parsed: ParsedPaper | None = None
    error: str | None = None


class IngestionPipeline:
    """Coordinate arXiv fetching, PDF parsing, and persistence.

    Each stage is delegated to an injected service so fetching, parsing, and
    storage remain independently testable and replaceable.
    """

    def __init__(
        self,
        arxiv_client: ArxivClient,
        pdf_parser: PDFParserService | None,
        pdf_cache_dir: Optional[Path] = None,
        max_concurrent_downloads: int = 5,
        max_concurrent_parsing: int = 3,
        settings: Optional[Settings] = None,
    ):
        """Initialize the ingestion coordinator with independent stage services.

        :param arxiv_client: Client for arXiv API operations
        :param pdf_parser: Service for parsing PDF documents
        :param pdf_cache_dir: Directory for caching downloaded PDFs
        :param max_concurrent_downloads: Maximum concurrent PDF downloads
        :param max_concurrent_parsing: Maximum concurrent PDF parsing operations
        :param settings: Application settings instance
        :type arxiv_client: ArxivClient
        :type pdf_parser: PDFParserService
        :type pdf_cache_dir: Optional[Path]
        :type max_concurrent_downloads: int
        :type max_concurrent_parsing: int
        :type settings: Optional[Settings]
        """
        from src.config import get_settings

        self.arxiv_client = arxiv_client
        self.pdf_parser = pdf_parser
        self.pdf_cache_dir = pdf_cache_dir or self.arxiv_client.pdf_cache_dir
        self.max_concurrent_downloads = max_concurrent_downloads
        self.max_concurrent_parsing = max_concurrent_parsing
        self.settings = settings or get_settings()

    async def fetch_and_process_papers(
        self,
        max_results: Optional[int] = None,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        process_pdfs: bool = True,
        store_to_db: bool = True,
        db_session: Optional[Session] = None,
        *,
        include_chunks: bool = False,
    ) -> Dict[str, Any]:
        """Fetch papers from arXiv, process PDFs, and store to database.

        :param max_results: Maximum papers to fetch
        :param from_date: Filter papers from this date (YYYYMMDD)
        :param to_date: Filter papers to this date (YYYYMMDD)
        :param process_pdfs: Whether to download and parse PDFs
        :param store_to_db: Whether to store results in database
        :param db_session: Database session (required if store_to_db=True)
        :param include_chunks: Include prepared chunks for the selected papers
        :type max_results: Optional[int]
        :type from_date: Optional[str]
        :type to_date: Optional[str]
        :type process_pdfs: bool
        :type store_to_db: bool
        :type db_session: Optional[Session]
        :returns: Dictionary with processing results and statistics
        :rtype: Dict[str, Any]
        """

        results = {
            "papers_fetched": 0,
            "pdfs_downloaded": 0,
            "pdfs_parsed": 0,
            "pdfs_skipped": 0,
            "papers_stored": 0,
            "papers_indexed": 0,
            "errors": [],
            "processing_time": 0,
        }

        prepared = {}
        if include_chunks:
            results["chunks"] = []
        parser_version = getattr(self.pdf_parser, "cache_version", None)
        start_time = datetime.now()

        try:
            if process_pdfs and self.pdf_parser is None:
                raise ValueError("A PDF parser is required when process_pdfs is enabled")
            # Step 1: Fetch paper metadata from arXiv
            papers = await self.arxiv_client.fetch_papers(
                max_results=max_results, from_date=from_date, to_date=to_date, sort_by="submittedDate", sort_order="descending"
            )

            results["errors"].extend(getattr(papers, "errors", ()))
            results["papers_fetched"] = len(papers)

            if not papers:
                logger.warning("No papers found")
                return results

            # Coalesce duplicate entries within the batch by versioned arXiv ID.
            papers = list({paper.arxiv_id: paper for paper in papers}.values())
            session = db_session if store_to_db else None
            if store_to_db and session is None:
                results["errors"].append("Database session not provided for storage")

            if not process_pdfs:
                if session is not None:
                    results["papers_stored"] = self._store_papers_to_db(papers, {}, session, results["errors"])
            else:
                completed = (
                    PaperRepository(session).get_processed_arxiv_ids(
                        [paper.arxiv_id for paper in papers], parser_version
                    )
                    if session is not None else set()
                )
                skipped = [paper for paper in papers if paper.arxiv_id in completed]
                pending = [paper for paper in papers if paper.arxiv_id not in completed]
                results["pdfs_skipped"] = len(skipped)
                if session is not None and include_chunks:
                    prepared.update(PaperRepository(session).get_parsed_texts(completed))
                if session is not None and skipped:
                    results["papers_stored"] = self._store_papers_to_db(skipped, {}, session, results["errors"])

                async with aclosing(self._process_pdfs_batch(pending)) as attempts:
                    async for paper, attempt in attempts:
                        results["pdfs_downloaded"] += int(attempt.path is not None)
                        results["pdfs_parsed"] += int(attempt.parsed is not None)
                        if include_chunks and attempt.parsed and attempt.parsed.pdf_content:
                            prepared[paper.arxiv_id] = attempt.parsed.pdf_content.raw_text
                        if attempt.error:
                            results["errors"].append(f"{paper.arxiv_id}: {attempt.error}")
                        if session is not None:
                            parsed = {paper.arxiv_id: attempt.parsed} if attempt.parsed else {}
                            results["papers_stored"] += self._store_papers_to_db(
                                [paper], parsed, session, results["errors"], attempt=attempt
                            )

            if include_chunks:
                manager = ChunkManager()
                for paper in papers:
                    chunks = self.prepare_chunks(manager, paper, prepared.get(paper.arxiv_id), parser_version)
                    results["chunks"].extend(chunk.to_dict() for chunk in chunks)

            # Calculate total processing time
            processing_time = (datetime.now() - start_time).total_seconds()
            results["processing_time"] = processing_time

            # Simple logging summary
            logger.info(
                f"Pipeline completed in {processing_time:.1f}s: {results['papers_fetched']} papers, {results['pdfs_downloaded']} PDFs, {len(results['errors'])} errors"
            )

            if results["errors"]:
                logger.warning("Errors summary:")
                for i, error in enumerate(results["errors"][:5], 1):  # Show first 5 errors
                    logger.warning(f"  {i}. {error}")
                if len(results["errors"]) > 5:
                    logger.warning(f"  ... and {len(results['errors']) - 5} more errors")

            return results

        except Exception as e:
            logger.error(f"Pipeline error: {e}")
            results["errors"].append(f"Pipeline error: {str(e)}")
            raise PipelineException(f"Pipeline execution failed: {e}") from e

    @staticmethod
    def prepare_chunks(
        manager: ChunkManager, paper: ArxivPaper, raw_text: str | None, parser_version: str | None
    ) -> list[DocumentChunk]:
        """Build the same searchable chunks for exports and database rebuilds."""
        source_text = manager.preprocess_text(raw_text) if raw_text else ""
        kind = "pdf" if source_text else "abstract"
        if not source_text:
            source_text = manager.preprocess_text(paper.abstract)
        url = f"https://arxiv.org/abs/{quote(paper.arxiv_id, safe='/')}"
        metadata = {
            "arxiv_id": paper.arxiv_id,
            "title": paper.title,
            "abstract": paper.abstract,
            "authors": paper.authors,
            "categories": paper.categories,
            "published_date": paper.published_date,
            "source_url": url,
            "content_kind": kind,
            "offset_basis": "cleaned_text",
        }
        if kind == "pdf" and parser_version:
            metadata["parser_version"] = parser_version
        chunks = manager.chunk(source_text, strategy="recursive", chunk_size=1200, overlap=120,
                               source=paper.arxiv_id, preprocess=False)
        for chunk in chunks:
            chunk.source = url
            chunk.metadata.update(metadata)
        return chunks

    async def _process_pdfs_batch(
        self, papers: List[ArxivPaper]
    ) -> AsyncIterator[tuple[ArxivPaper, PdfAttempt]]:
        """Yield outcomes as they finish so the caller can commit each one."""
        download_semaphore = asyncio.Semaphore(self.max_concurrent_downloads)
        parse_semaphore = asyncio.Semaphore(self.max_concurrent_parsing)

        async def process(paper: ArxivPaper) -> tuple[ArxivPaper, PdfAttempt]:
            return paper, await self._download_and_parse_pipeline(paper, download_semaphore, parse_semaphore)

        tasks = [asyncio.create_task(process(paper)) for paper in papers]
        try:
            for task in asyncio.as_completed(tasks):
                yield await task
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _download_and_parse_pipeline(
        self, paper: ArxivPaper, download_semaphore: asyncio.Semaphore, parse_semaphore: asyncio.Semaphore
    ) -> PdfAttempt:
        try:
            async with download_semaphore:
                pdf_path = await self.arxiv_client.download_pdf(paper, False)
        except Exception as exc:
            return PdfAttempt(error=f"Download failed ({type(exc).__name__})")

        if pdf_path is None:
            return PdfAttempt(error="Download failed: no PDF returned")

        try:
            async with parse_semaphore:
                content = await self.pdf_parser.parse_pdf(pdf_path)
            if content is None or not content.raw_text.strip():
                return PdfAttempt(path=pdf_path, error="Parse failed: no PDF text returned")
            parsed = ParsedPaper(
                arxiv_metadata=ArxivMetadata(**paper.model_dump()),
                pdf_content=content,
                pdf_path=str(pdf_path),
            )
        except Exception as exc:
            return PdfAttempt(path=pdf_path, error=f"Parse failed ({type(exc).__name__})")
        return PdfAttempt(path=pdf_path, parsed=parsed)

    def _serialize_parsed_content(self, parsed_paper: ParsedPaper) -> Dict[str, Any]:
        """Serialize ParsedPaper content for database storage.

        :param parsed_paper: ParsedPaper object with PDF content
        :type parsed_paper: ParsedPaper
        :returns: Dictionary with serialized content for database storage
        :rtype: Dict[str, Any]
        """
        try:
            pdf_content = parsed_paper.pdf_content

            # Serialize sections
            sections = [section.model_dump(exclude_none=True) for section in pdf_content.sections]

            # Serialize references
            references = list(pdf_content.references)  #

            return {
                "raw_text": pdf_content.raw_text,
                "sections": sections,
                "references": references,
                "parser_used": pdf_content.parser_used.value if pdf_content.parser_used else None,
                "parser_metadata": {
                    **pdf_content.metadata,
                    **({"parser_version": self.pdf_parser.cache_version} if getattr(self.pdf_parser, "cache_version", None) else {}),
                },
                "pdf_processed": True,
                **({"pdf_path": parsed_paper.pdf_path} if parsed_paper.pdf_path else {}),
                "pdf_processing_date": datetime.now(),
            }
        except Exception as e:
            logger.error(f"Failed to serialize parsed content: {e}")
            return {"pdf_processed": False, "parser_metadata": {"error": str(e)}}

    def _store_papers_to_db(
        self,
        papers: List[ArxivPaper],
        parsed_papers: Dict[str, ParsedPaper],
        db_session: Session,
        errors: Optional[List[str]] = None,
        *,
        attempt: PdfAttempt | None = None,
    ) -> int:
        """
        Store papers and parsed content to database with comprehensive content storage.

        Args:
            papers: List of ArxivPaper metadata
            parsed_papers: Dictionary of parsed PDF content by arxiv_id
            db_session: Database session

        Returns:
            Number of papers stored successfully
        """
        paper_repo = PaperRepository(db_session)
        stored_count = 0

        for paper in papers:
            try:
                # Get parsed content if available
                parsed_paper = parsed_papers.get(paper.arxiv_id)

                # Base paper data
                published_date = (
                    date_parser.parse(paper.published_date) if isinstance(paper.published_date, str) else paper.published_date
                )
                paper_data = {
                    "arxiv_id": paper.arxiv_id,
                    "title": paper.title,
                    "authors": paper.authors,
                    "abstract": paper.abstract,
                    "categories": paper.categories,
                    "published_date": published_date,
                    "pdf_url": paper.pdf_url,
                }

                # Add parsed content if available
                if parsed_paper:
                    parsed_content = self._serialize_parsed_content(parsed_paper)
                    if not parsed_content.get("pdf_processed"):
                        raise ValueError(f"Invalid parsed content: {parsed_content}")
                    paper_data.update(parsed_content)
                    logger.debug(
                        f"Storing paper {paper.arxiv_id} with parsed content ({len(parsed_content.get('raw_text', '')) if parsed_content.get('raw_text') else 0} chars)"
                    )
                elif attempt is not None and attempt.error is not None:
                    paper_data.update(processing_stage="failed", processing_error=attempt.error)
                    if attempt.path is not None:
                        paper_data["pdf_path"] = str(attempt.path)


                paper_create = PaperCreate(**paper_data)
                stored_paper = paper_repo.upsert(paper_create)

                if stored_paper:
                    stored_count += 1
                    content_info = "with parsed content" if parsed_paper else "metadata only"
                    logger.debug(f"Stored paper {paper.arxiv_id} to database ({content_info})")

            except Exception as e:
                # Repository upserts commit each paper independently. Recover the
                # session so a failed paper does not poison subsequent writes.
                db_session.rollback()
                message = f"Failed to store paper {paper.arxiv_id}: {e}"
                logger.error(message)
                if errors is not None:
                    errors.append(message)

        logger.info("Committed %d papers to database", stored_count)

        return stored_count


def make_ingestion_pipeline(
    arxiv_client: ArxivClient,
    pdf_parser: PDFParserService | None,
    pdf_cache_dir: Optional[Path] = None,
    settings: Optional[Settings] = None,
) -> IngestionPipeline:
    """Create a configured modular ingestion pipeline.

    :param arxiv_client: Client for arXiv API operations
    :param pdf_parser: Service for parsing PDF documents
    :param pdf_cache_dir: Directory for caching downloaded PDFs
    :param settings: Application settings instance (uses default if None)
    :type arxiv_client: ArxivClient
    :type pdf_parser: PDFParserService
    :type pdf_cache_dir: Optional[Path]
    :type settings: Optional[Settings]
    :returns: Configured ingestion pipeline
    :rtype: IngestionPipeline
    """
    from src.config import get_settings

    if settings is None:
        settings = get_settings()

    return IngestionPipeline(
        arxiv_client=arxiv_client,
        pdf_parser=pdf_parser,
        pdf_cache_dir=pdf_cache_dir,
        max_concurrent_downloads=settings.arxiv.max_concurrent_downloads,
        max_concurrent_parsing=settings.arxiv.max_concurrent_parsing,
        settings=settings,
    )


# Compatibility aliases for existing notebooks and callers.
MetadataFetcher = IngestionPipeline
make_metadata_fetcher = make_ingestion_pipeline
