# Processing Flow

## High-level flow

1. Metadata is loaded from the arXiv source data.
2. A paper record or abstract text is selected for processing.
3. The text is optionally cleaned by `TextPreprocessor`.
4. A `ChunkManager` chooses a chunking strategy.
5. The selected strategy creates `DocumentChunk` objects.
6. Chunk metadata is attached for retrieval and provenance.
7. Chunks can be serialized to JSON or passed into the retrieval stack.

## Practical flow for this project

```text
JSON metadata file
        |
        v
paper record / abstract text
        |
        v
TextPreprocessor.clean_text()
        |
        v
ChunkManager.chunk(..., strategy=...)
        |
        +--> FixedSizeChunker
        +--> RecursiveChunker
        +--> SentenceChunker
        +--> SemanticChunker
        |
        v
DocumentChunk[]
        |
        v
metadata + source + text persisted for retrieval
```

## Data source path used in experiments

The chunking notebook reads the tracked [sample metadata fixture](../src/test/fixtures/sample_arxiv_metadata.json).

They extract an abstract or paper text and then pass it into the chunking API rather than having the processing package load the JSON file itself.

## Processing package responsibilities

- [services/processing/cleaner.py](../src/services/processing/cleaner.py): normalize and clean raw text
- [services/processing/document.py](../src/services/processing/document.py): define `Document` and `DocumentChunk`
- [services/processing/chunker.py](../src/services/processing/chunker.py): choose and run strategy
- [services/processing/strategies](../src/services/processing/strategies): strategy implementations

The modular ingestion coordinator lives in
[services/ingestion/pipeline.py](../src/services/ingestion/pipeline.py). Downloaded
PDFs are written to `data/raw/`; processed metadata and derived artifacts belong
under `data/processed/`.

## Chunk boundaries and identity

Fixed and recursive chunk sizes and overlap are measured in characters.
Recursive chunking prefers paragraph, line, sentence, then word boundaries.
Sentence chunking uses a word budget and up to the requested number of
overlapping sentences. One long sentence can exceed the word budget.
Semantic chunking uses a cosine similarity threshold and an optional embedding
function. With no embedding function it returns a single span. The semantic
constructor accepts size and overlap for compatibility with the manager.

Offsets are zero-based, end-exclusive character positions in cleaned text when
preprocessing is enabled, or in the original text otherwise. The chunk ID
includes the document ID, versioned strategy, exact span and text. Supply the
versioned arXiv ID as the manager's source or the document's ID to carry paper
identity into the index.

## Notes

The processing layer is intentionally text-oriented. It accepts a string or a `Document` object, and it emits chunk objects with a standard schema so the ingestion and retrieval layers can remain decoupled from the specific chunking algorithm.
