"""Web search: the Brave Search key stays out of the log (#195)."""

import pytest

from consensus.tools_builtin import _brave_search


@pytest.mark.parametrize("key", ["BSA-SECRET\nX", "BSA-SECRET ", "BSA-SECR\u00c9T"])
async def test_a_brave_key_that_cannot_be_sent_is_not_logged(key, caplog):
    assert await _brave_search("x", 1, key) is None, "DuckDuckGo takes over"
    assert "Brave Search API key cannot be sent" in caplog.text
    assert "BSA-" not in caplog.text
