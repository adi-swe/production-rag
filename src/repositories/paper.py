from datetime import datetime, timezone
from typing import List, Optional
from uuid import UUID

from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from src.models.paper import Paper
from src.schemas.arxiv.paper import PaperCreate


class PaperRepository:
    def __init__(self, session: Session):
        self.session = session

    def create(self, paper: PaperCreate) -> Paper:
        values = self._values(paper)
        db_paper = Paper(**values)
        self.session.add(db_paper)
        self.session.commit()
        self.session.refresh(db_paper)
        return db_paper

    def get_by_arxiv_id(self, arxiv_id: str) -> Optional[Paper]:
        stmt = select(Paper).where(Paper.arxiv_id == arxiv_id)
        return self.session.scalar(stmt)

    def get_processed_arxiv_ids(
        self, arxiv_ids: list[str], parser_version: str | None = None
    ) -> set[str]:
        if not arxiv_ids:
            return set()
        statement = select(Paper.arxiv_id).where(
            Paper.arxiv_id.in_(arxiv_ids), Paper.pdf_processed.is_(True)
        )
        if parser_version is not None:
            statement = statement.where(
                Paper.raw_text.is_not(None),
                Paper.parser_metadata["parser_version"].as_string() == parser_version,
            )
        return set(self.session.scalars(statement))

    def get_parsed_texts(self, arxiv_ids: set[str]) -> dict[str, str]:
        if not arxiv_ids:
            return {}
        statement = select(Paper.arxiv_id, Paper.raw_text).where(
            Paper.arxiv_id.in_(arxiv_ids), Paper.raw_text.is_not(None)
        )
        return {arxiv_id: text for arxiv_id, text in self.session.execute(statement)}

    def get_by_id(self, paper_id: UUID) -> Optional[Paper]:
        stmt = select(Paper).where(Paper.id == paper_id)
        return self.session.scalar(stmt)

    def get_all(self, limit: int = 100, offset: int = 0) -> List[Paper]:
        stmt = select(Paper).order_by(Paper.published_date.desc()).limit(limit).offset(offset)
        return list(self.session.scalars(stmt))

    def get_count(self) -> int:
        stmt = select(func.count(Paper.id))
        return self.session.scalar(stmt) or 0

    def get_processed_papers(self, limit: int = 100, offset: int = 0) -> List[Paper]:
        """Get papers that have been successfully processed with PDF content."""
        stmt = (
            select(Paper)
            .where(Paper.pdf_processed == True)
            .order_by(Paper.pdf_processing_date.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(self.session.scalars(stmt))

    def get_unprocessed_papers(self, limit: int = 100, offset: int = 0) -> List[Paper]:
        """Get papers that haven't been processed for PDF content yet."""
        stmt = select(Paper).where(Paper.pdf_processed == False).order_by(Paper.published_date.desc()).limit(limit).offset(offset)
        return list(self.session.scalars(stmt))

    def get_papers_with_raw_text(self, limit: int = 100, offset: int = 0) -> List[Paper]:
        """Get papers that have raw text content stored."""
        stmt = select(Paper).where(Paper.raw_text != None).order_by(Paper.pdf_processing_date.desc()).limit(limit).offset(offset)
        return list(self.session.scalars(stmt))

    def get_processing_stats(self) -> dict:
        """Get statistics about PDF processing status."""
        total_papers = self.get_count()

        # Count processed papers
        processed_stmt = select(func.count(Paper.id)).where(Paper.pdf_processed == True)
        processed_papers = self.session.scalar(processed_stmt) or 0

        # Count papers with text
        text_stmt = select(func.count(Paper.id)).where(Paper.raw_text != None)
        papers_with_text = self.session.scalar(text_stmt) or 0

        return {
            "total_papers": total_papers,
            "processed_papers": processed_papers,
            "papers_with_text": papers_with_text,
            "processing_rate": (processed_papers / total_papers * 100) if total_papers > 0 else 0,
            "text_extraction_rate": (papers_with_text / processed_papers * 100) if processed_papers > 0 else 0,
        }

    def update(self, paper: Paper) -> Paper:
        self.session.add(paper)
        self.session.commit()
        self.session.refresh(paper)
        return paper

    @staticmethod
    def _values(paper: PaperCreate) -> dict:
        values = paper.model_dump(exclude_unset=True)
        if values.get("pdf_processed"):
            values.setdefault("processing_stage", "parsed")
            values.setdefault("processing_error", None)
        return values

    def upsert(self, paper_create: PaperCreate) -> Paper:
        values = self._values(paper_create)
        # A late failure can race with a successful attempt in another worker.
        # Preserve the successful PDF state when upserting that failure.
        failure_fields = ("processing_stage", "processing_error", "pdf_path")
        is_failure = values.get("processing_stage") == "failed"
        if self.session.get_bind().dialect.name == "postgresql":
            statement = insert(Paper).values(**values)
            updates = {
                name: statement.excluded[name]
                for name in values
                if name != "arxiv_id"
            }
            if is_failure:
                for name in failure_fields:
                    if name in updates:
                        updates[name] = case((Paper.pdf_processed.is_(True), getattr(Paper, name)), else_=updates[name])
            updates["updated_at"] = datetime.now(timezone.utc)
            statement = statement.on_conflict_do_update(
                index_elements=[Paper.arxiv_id], set_=updates
            ).returning(Paper)
            paper = self.session.scalars(
                statement, execution_options={"populate_existing": True}
            ).one()
            self.session.commit()
            return paper

        existing_paper = self.get_by_arxiv_id(paper_create.arxiv_id)
        if existing_paper is None:
            return self.create(paper_create)
        for key, value in values.items():
            if is_failure and existing_paper.pdf_processed is True and key in failure_fields:
                continue
            setattr(existing_paper, key, value)
        return self.update(existing_paper)
