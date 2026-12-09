import re
from abc import ABC, abstractmethod

from ..document import Document, DocumentChunk


class ChunkingStrategy(ABC):
    """
    Base interface for all chunking strategies.
    """

    @abstractmethod
    def chunk(
        self,
        document: Document | str,
        source: str = "",
        document_id: str = "",
    ) -> list[DocumentChunk]:
        """
        Split a document or raw text string into chunks.
        """
        raise NotImplementedError


def sentence_spans(text: str) -> list[tuple[int, int]]:
    """Locate sentences using punctuation followed by whitespace."""
    spans = []
    start = len(text) - len(text.lstrip())
    end = len(text.rstrip())
    for separator in re.finditer(r"(?<=[.!?])\s+", text):
        if start < separator.start():
            spans.append((start, separator.start()))
        start = separator.end()
    if start < end:
        spans.append((start, end))
    return spans
