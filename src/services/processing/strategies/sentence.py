from ..document import Document, DocumentChunk, chunk_identity
from .base import ChunkingStrategy, sentence_spans


class SentenceChunker(ChunkingStrategy):
    """
    Groups sentences until the approximate word limit is reached.
    """

    def __init__(
        self,
        max_words: int = 500,
        overlap_sentences: int = 1,
        chunk_size: int | None = None,
        overlap: int | None = None,
    ):
        if chunk_size is not None:
            max_words = chunk_size

        if overlap is not None:
            overlap_sentences = overlap

        if max_words <= 0:
            raise ValueError("max_words must be greater than 0")

        if overlap_sentences < 0:
            raise ValueError("overlap_sentences cannot be negative")

        self.max_words = max_words
        self.overlap_sentences = overlap_sentences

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

        spans = sentence_spans(text)
        chunks: list[DocumentChunk] = []
        first = 0
        words = [len(text[start:end].split()) for start, end in spans]

        while first < len(spans):
            stop = first + 1
            word_count = words[first]
            while stop < len(spans) and word_count + words[stop] <= self.max_words:
                word_count += words[stop]
                stop += 1
            start, end = spans[first][0], spans[stop - 1][1]
            chunk_text = text[start:end]
            chunks.append(DocumentChunk(
                chunk_id=chunk_identity(document_id, "sentence-v1", start, end, chunk_text),
                document_id=document_id,
                chunk_index=len(chunks),
                text=chunk_text,
                start_idx=start,
                end_idx=end,
                source=source,
                metadata={**metadata, "max_words": self.max_words, "overlap_sentences": self.overlap_sentences},
            ))
            if stop == len(spans):
                break

            next_first = max(first + 1, stop - self.overlap_sentences)
            # Keep only as much overlap as fits alongside the next sentence.
            for index in range(first, next_first):
                word_count -= words[index]
            while next_first < stop and word_count + words[stop] > self.max_words:
                word_count -= words[next_first]
                next_first += 1
            first = next_first
        return chunks
