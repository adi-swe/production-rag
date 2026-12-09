import json
from unittest.mock import patch

from src.services.opensearch.__main__ import main


def _chunk():
    return {
        "chunk_id": "fixture",
        "document_id": "2401.00001v2",
        "chunk_index": 0,
        "text": "BM25 evidence",
        "start_idx": 0,
        "end_idx": 13,
        "source": "https://arxiv.org/abs/2401.00001v2",
        "metadata": {"content_kind": "abstract"},
    }


def test_indexing_cli_validates_the_whole_export_before_writes(tmp_path, capsys):
    export = tmp_path / "chunks.jsonl"
    record = json.dumps(_chunk())
    export.write_text(f"{record}\n{record}\n")
    with patch("src.services.opensearch.__main__.make_opensearch_client_fresh") as make:
        assert main([str(export)]) == 1
        make.assert_not_called()
    assert ":2: duplicate chunk ID" in capsys.readouterr().err


def test_indexing_cli_uses_stable_chunks_and_reports_partial_bulk_errors(tmp_path, capsys):
    export = tmp_path / "chunks.jsonl"
    export.write_text(json.dumps(_chunk()) + "\n")

    with patch("src.services.opensearch.__main__.make_opensearch_client_fresh") as make:
        client = make.return_value
        client.bulk_index_chunks.return_value = {"success": 0, "failed": 1}
        assert main([str(export)]) == 1
        client.ensure_chunk_index.assert_called_once()
        client.bulk_index_chunks.assert_called_once_with([{"chunk_data": _chunk()}])
        client.client.close.assert_called_once()
    assert json.loads(capsys.readouterr().out) == {"success": 0, "failed": 1}
