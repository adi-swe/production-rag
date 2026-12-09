from ..document import Document, DocumentChunk, chunk_identity
from .base import ChunkingStrategy


class RecursiveChunker(ChunkingStrategy):
    """
    Recursively splits text using progressively smaller separators.
    """

    def __init__(
        self,
        chunk_size: int = 1000,
        overlap: int = 100,
        separators: list[str] | None = None,
    ):
        if chunk_size <= 0:
            raise ValueError("chunk_size must be greater than 0")

        if separators and any(not separator for separator in separators):
            raise ValueError("separators must be nonempty")

        if overlap < 0 or overlap >= chunk_size:
            raise ValueError("overlap must be >= 0 and < chunk_size")

        self.chunk_size = chunk_size
        self.overlap = overlap
        self.separators = separators or ["\n\n", "\n", ". ", " "]

    def chunk(
        self,
        document: Document | str,
        source: str = "",
        document_id: str = "",
    ) -> list[DocumentChunk]:
        text = document.text if isinstance(document, Document) else str(document)
        document_id = document_id or (
            document.document_id if isinstance(document, Document) else source or "document"
        )
        metadata = document.metadata.copy() if isinstance(document, Document) else {}
        source = source or (document.source or document.metadata.get("source", "") if isinstance(document, Document) else "")

        result: list[DocumentChunk] = []
        start = 0
        while start < len(text):
            end = min(start + self.chunk_size, len(text))
            if end < len(text):
                # Search for the highest-priority boundary that advances beyond overlap.
                for separator in self.separators:
                    earliest = max(start, start + self.overlap + 1 - len(separator))
                    boundary = text.rfind(separator, earliest, end)
                    if boundary != -1:
                        end = boundary + len(separator)
                        break
            chunk_text = text[start:end]
            result.append(
                DocumentChunk(
                    chunk_id=chunk_identity(document_id, "recursive-v1", start, end, chunk_text),
                    document_id=document_id,
                    chunk_index=len(result),
                    text=chunk_text,
                    start_idx=start,
                    end_idx=end,
                    source=source,
                    metadata={**metadata, "chunk_size": self.chunk_size, "overlap": self.overlap},
                )
            )
            if end == len(text):
                break
            start = end - self.overlap
        return result
