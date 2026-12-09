from collections.abc import Callable

from ..document import Document, DocumentChunk, chunk_identity
from .base import ChunkingStrategy, sentence_spans


class SemanticChunker(ChunkingStrategy):
    """
    Splits text when semantic similarity between neighboring sentences falls below a threshold.
    """

    def __init__(
        self,
        embed: Callable[[list[str]], list[list[float]]] | None = None,
        similarity_threshold: float = 0.5,
        chunk_size: int = 500,
        overlap: int = 50,
    ):
        if not 0 <= similarity_threshold <= 1:
            raise ValueError("similarity_threshold must be between 0 and 1")

        self.embed = embed
        self.similarity_threshold = similarity_threshold
        self.chunk_size = chunk_size
        self.overlap = overlap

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
        if not spans:
            return []

        boundaries = [0]
        if self.embed is not None and len(spans) > 1:
            embeddings = self.embed([text[start:end] for start, end in spans])
            if len(embeddings) != len(spans) or len({len(v) for v in embeddings}) != 1 or not embeddings[0]:
                raise ValueError("Expected one equal-sized, nonempty embedding per sentence")
            for index in range(1, len(spans)):
                if self._cosine_similarity(embeddings[index - 1], embeddings[index]) < self.similarity_threshold:
                    boundaries.append(index)
        boundaries.append(len(spans))
        return [
            self._create_chunk(text, document_id, index, spans[first][0], spans[stop - 1][1], metadata, source)
            for index, (first, stop) in enumerate(zip(boundaries, boundaries[1:]))
        ]

    @staticmethod
    def _cosine_similarity(vector_a: list[float], vector_b: list[float]) -> float:
        dot_product = sum(a * b for a, b in zip(vector_a, vector_b))
        magnitude_a = sum(a * a for a in vector_a) ** 0.5
        magnitude_b = sum(b * b for b in vector_b) ** 0.5

        if magnitude_a == 0 or magnitude_b == 0:
            return 0.0

        return dot_product / (magnitude_a * magnitude_b)

    def _create_chunk(
        self,
        text: str,
        document_id: str,
        chunk_index: int,
        start_idx: int,
        end_idx: int,
        metadata: dict,
        source: str,
    ) -> DocumentChunk:
        text = text[start_idx:end_idx]
        return DocumentChunk(
            chunk_id=chunk_identity(document_id, "semantic-v1", start_idx, end_idx, text),
            document_id=document_id,
            chunk_index=chunk_index,
            text=text,
            start_idx=start_idx,
            end_idx=end_idx,
            source=source,
            metadata={
                **metadata,
                "similarity_threshold": self.similarity_threshold,
            },
        )
