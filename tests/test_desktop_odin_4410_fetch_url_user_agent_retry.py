"""Odin 4.41.0's tests/test_fetch_url_user_agent_retry.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

from unittest.mock import AsyncMock

import pytest

from src.tools import safe_fetch as transport
from src.tools import web

_APP_SHELL = (b'<!doctype html><html><head><title>My App</title><script src="/a.js"></script>'
              b'</head><body><div id="app"></div><noscript>Enable JavaScript.</noscript>'
              b'<script>window.boot()</script></body></html>')


@pytest.mark.parametrize("body, expected_note", [
    (_APP_SHELL, True),
    (b"<html><body><div id='root'></div></body></html>", True),
    # Static text the extractor drops: the note must not claim there was none.
    (b"<html><body><header>Scheduled maintenance</header></body></html>", True),
    (b"<html><body><p>Hello there</p></body></html>", False),
])
async def test_html_without_server_text_says_so(body, expected_note, monkeypatch):
    """#859: a JavaScript-built page used to come back as an empty success."""
    fetch = AsyncMock(return_value=transport.SafeFetchResponse(
        200, {}, body, "text/html", "https://example.test", "OK"))
    monkeypatch.setattr(transport, "safe_fetch", fetch)
    result = await web.fetch_url("https://example.test")
    if expected_note:
        assert result == ("(No readable text was extracted from this HTML page; it may require "
                          "JavaScript. Try browser_read_page.)")
    else:
        assert result.strip() == "Hello there"
