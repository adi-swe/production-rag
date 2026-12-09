from unittest.mock import MagicMock, patch

import pytest
from opensearchpy import ConnectionTimeout

from src.services.opensearch.rebuild import rebuild_chunk_index


@pytest.mark.parametrize("failure_point", ["bulk", "publication"])
def test_rebuild_keeps_the_serving_index_on_failure(failure_point):
    session = MagicMock()
    session.scalar.return_value = True
    client = MagicMock()
    client.index_name = "papers-chunks"
    client.ensure_chunk_index.return_value = True
    client.bulk_index_chunks.return_value = {"success": 1, "failed": 0}
    client.client.count.return_value = {"count": 1, "_shards": {"failed": 0}}
    indices = client.client.indices
    previous = "papers-chunks-rebuild-0123456789ab"
    indices.get_alias.return_value = {previous: {"aliases": {"papers-chunks": {}}}}

    if failure_point == "bulk":
        client.bulk_index_chunks.return_value = {"success": 0, "failed": 1}
    else:
        indices.update_aliases.side_effect = ConnectionTimeout()

    with patch("src.services.opensearch.rebuild._chunks", return_value=iter([{"chunk_data": {}}])):
        with pytest.raises((ValueError, ConnectionTimeout)):
            rebuild_chunk_index(client, session)

    candidate = client.ensure_chunk_index.call_args.kwargs["index"]
    if failure_point == "bulk":
        indices.update_aliases.assert_not_called()
        indices.delete.assert_called_once_with(index=candidate)
    else:
        indices.update_aliases.assert_called_once_with(body={"actions": [
            {"remove_index": {"index": previous}},
            {"add": {"index": candidate, "alias": "papers-chunks", "is_write_index": True}},
        ]})
        indices.delete.assert_not_called()
