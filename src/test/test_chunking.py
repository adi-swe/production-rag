import json
from pathlib import Path

import pytest

from src.services.processing.chunker import ChunkManager
from src.services.processing.document import Document
from src.services.processing.strategies.fixed_size import FixedSizeChunker
from src.services.processing.strategies.recursive import RecursiveChunker
from src.services.processing.strategies.semantic import SemanticChunker
from src.services.processing.strategies.sentence import SentenceChunker


@pytest.mark.parametrize("overlap", [0, 1, 4])
def test_fixed_chunks_cover_source_with_exact_spans(overlap):
    text = "abcdefghijklmnopqrstuvwxyz"
    chunks = FixedSizeChunker(chunk_size=7, overlap=overlap).chunk(text)
    covered = set()
    for index, chunk in enumerate(chunks):
        assert chunk.text == text[chunk.start_idx:chunk.end_idx]
        assert 0 < len(chunk.text) <= 7
        assert chunk.chunk_index == index
        covered.update(range(chunk.start_idx, chunk.end_idx))
        if index:
            assert chunks[index - 1].end_idx - chunk.start_idx == min(overlap, len(chunk.text))
    assert covered == set(range(len(text)))


@pytest.mark.parametrize("chunker", [FixedSizeChunker, RecursiveChunker])
@pytest.mark.parametrize("size,overlap", [(0, 0), (-1, 0), (5, -1), (5, 5), (5, 6)])
def test_invalid_chunk_boundaries_are_rejected(chunker, size, overlap):
    with pytest.raises(ValueError):
        chunker(chunk_size=size, overlap=overlap)


@pytest.mark.parametrize("chunker", [FixedSizeChunker(), RecursiveChunker(), SentenceChunker(), SemanticChunker()])
def test_empty_text_has_no_chunks(chunker):
    assert chunker.chunk("") == []


def test_fixed_chunks_preserve_identity_and_isolate_metadata():
    document = Document("paper-v2", "abcdefghij", {"title": "Paper", "source": "arxiv"})
    chunks = FixedSizeChunker(chunk_size=4, overlap=0).chunk(document)
    assert all(c.document_id == "paper-v2" and c.source == "arxiv" for c in chunks)
    assert all(c.metadata["title"] == "Paper" for c in chunks)
    chunks[0].metadata["title"] = "Changed"
    assert document.metadata["title"] == "Paper"
    assert chunks[1].metadata["title"] == "Paper"


def test_manager_attaches_paper_metadata_and_source():
    chunks = ChunkManager().chunk_with_metadata(
        "A paper about retrieval.", chunk_size=10, overlap=2,
        source="2401.00001v2", metadata={"title": "Retrieval", "category": "cs.AI"},
    )
    assert chunks
    assert all(c.source == "2401.00001v2" and c.document_id == "2401.00001v2" for c in chunks)
    assert all(c.metadata["title"] == "Retrieval" for c in chunks)


def test_unknown_strategy_is_rejected():
    with pytest.raises(ValueError, match="Unknown strategy"):
        ChunkManager().chunk("text", strategy="unknown", chunk_size=10, overlap=0)


def test_semantic_boundaries_follow_supplied_embeddings():
    text = "First topic. Related topic. Different topic."
    chunker = SemanticChunker(embed=lambda sentences: [[1, 0], [1, 0], [0, 1]])
    chunks = chunker.chunk(text, document_id="paper")
    assert [c.text for c in chunks] == ["First topic. Related topic.", "Different topic."]
    assert len({c.chunk_id for c in chunks}) == len(chunks)


def test_semantic_single_sentence_preserves_text():
    chunks = SemanticChunker().chunk("Only one sentence.")
    assert [c.text for c in chunks] == ["Only one sentence."]


def test_sentence_zero_overlap_does_not_repeat_content():
    chunks = SentenceChunker(max_words=2, overlap_sentences=0).chunk(
        "One two. Three four. Five six."
    )
    assert [c.text for c in chunks] == ["One two.", "Three four.", "Five six."]


def test_recursive_preserves_separators_and_covers_text_with_overlap():
    text = "  First line.\n\nNext line.\n" + "x" * 45
    chunks = RecursiveChunker(chunk_size=15, overlap=4).chunk(text)
    assert chunks[0].start_idx == 0
    assert chunks[-1].end_idx == len(text)
    for index, chunk in enumerate(chunks):
        assert chunk.text == text[chunk.start_idx:chunk.end_idx]
        assert 4 < len(chunk.text) <= 15
        if index:
            assert chunks[index - 1].end_idx - chunk.start_idx == 4
            assert chunk.end_idx > chunks[index - 1].end_idx


@pytest.mark.parametrize("chunker", [
    SentenceChunker(max_words=4, overlap_sentences=1),
    SemanticChunker(embed=lambda _sentences: [[1, 0], [1, 0], [0, 1]]),
])
def test_sentence_based_chunks_report_exact_spans(chunker):
    text = "  First topic.\n\nRelated topic.  Different topic.  "
    chunks = chunker.chunk(text)
    assert len(chunks) == 2
    assert all(c.text == text[c.start_idx:c.end_idx] for c in chunks)


@pytest.mark.parametrize("strategy", ["fixed", "recursive"])
def test_baseline_chunks_have_stable_paper_identity_and_cleaned_offsets(strategy):
    fixture = Path(__file__).parent / "fixtures" / "sample_arxiv_metadata.json"
    paper = json.loads(fixture.read_text())["papers"][0]
    manager = ChunkManager()
    args = {"strategy": strategy, "chunk_size": 30, "overlap": 5, "metadata": paper}
    text = "\n\n  " + paper["abstract"]
    chunks = manager.chunk_with_metadata(text, source=paper["arxiv_id"], **args)
    repeated = manager.chunk_with_metadata(text, source=paper["arxiv_id"], **args)
    new_version = manager.chunk_with_metadata(text, source="fixture-paper-v2", **args)
    cleaned = manager.preprocess_text(text)
    ids = {c.chunk_id for c in chunks}
    assert len(ids) == len(chunks) > 1
    assert ids == {c.chunk_id for c in repeated}
    assert ids.isdisjoint(c.chunk_id for c in new_version)
    assert all(c.text == cleaned[c.start_idx:c.end_idx] for c in chunks)
    assert all(c.document_id == c.source == paper["arxiv_id"] for c in chunks)
    assert all(c.metadata["title"] == paper["title"] for c in chunks)
