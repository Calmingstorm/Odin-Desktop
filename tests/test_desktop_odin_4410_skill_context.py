"""Odin 4.41.0's tests/test_skill_context.py: the cases his 4.37.0 to 4.41.0 changed or added."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.tools.skill_context import SkillContext


def _ctx(tmp_path=None, **kw):
    ex = MagicMock()
    ex.execute = AsyncMock(return_value="tool output")
    ex._run_on_host = AsyncMock(return_value=("cmd output", 0))
    ex.config = SimpleNamespace(hosts={"srv": {}})
    mem = str(tmp_path / "mem.json") if tmp_path else None
    kw.setdefault("tool_executor", ex)
    return SkillContext(skill_name="testskill", memory_path=mem, **kw)


# --------------------------------------------------------------------------- #
# HTTP (fake session, is_url_blocked patched)
# --------------------------------------------------------------------------- #
class TestHttp:
    @pytest.mark.parametrize("content_type, body", [
        ("application/pdf", b"%PDF-1.7\n\xe2\xe3\xcf\xd3\x00"),
        ("application/pdf", b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"),
        ("", b"\r\n  %PDF-1.5\n%%EOF\n"),
        ("audio/mpeg", b"ID3\x04\x00\xff\xfb"),
        ("application/zip", b"PK\x03\x04\x00\xff"),
        ("application/vnd.openxmlformats-officedocument.wordprocessingml.document",
         b"PK\x03\x04\x14\x00\xe9"),
        ("", b"\x7fELF\x02\x01\x00\xff"),
    ])
    async def test_a_file_comes_back_as_its_bytes(self, content_type, body):
        """#915: a PDF, a sound file or an archive was decoded as text, which
        destroyed it; http_post did the same to images."""
        from src.tools.safe_fetch import SafeFetchResponse

        async def fetch(url, **_kwargs):
            return SafeFetchResponse(200, {}, body, content_type, url, "")

        async def image(url, **_kwargs):
            return SafeFetchResponse(200, {}, b"\x89PNG\x00\xff", "image/png", url, "")

        c = _ctx()
        with patch("src.tools.skill_context.is_url_blocked", return_value=False):
            with patch("src.tools.safe_fetch.safe_fetch", fetch):
                assert await c.http_get("http://ok") == body
                assert await c.http_post("http://ok", json={}) == body
            with patch("src.tools.safe_fetch.safe_fetch", image):
                assert await c.http_post("http://ok", json={}) == b"\x89PNG\x00\xff"
        assert c._tracker.bytes_downloaded == len(body) * 2 + 6

    @pytest.mark.parametrize("encoding", ["UTF-16LE", "UTF-16BE", "UTF-32LE", "UTF-32BE"])
    async def test_declared_wide_text_does_not_become_a_binary_file(self, encoding):
        from src.tools.safe_fetch import SafeFetchResponse
        from src.tools.web import fetch_url

        text = "SELECT id, name FROM customers;"
        kind = f"application/sql; charset={encoding}"
        url = "https://example.com/example.sql"
        response = SafeFetchResponse(200, {}, text.encode(encoding), kind, url, "OK")
        with (
            patch("src.tools.skill_context.is_url_blocked", return_value=False),
            patch("src.tools.safe_fetch.safe_fetch", AsyncMock(return_value=response)),
        ):
            assert await fetch_url(url) == text
            assert await _ctx().http_get(url) == text
            assert await _ctx().http_post(url) == text

    async def test_text_sent_as_a_file_type_is_as_before(self):
        from src.tools.safe_fetch import SafeFetchResponse

        async def fetch(url, **_kwargs):
            return SafeFetchResponse(200, {}, b"plain log line\n", kind, url, "")

        c = _ctx()
        with (
            patch("src.tools.skill_context.is_url_blocked", return_value=False),
            patch("src.tools.safe_fetch.safe_fetch", fetch),
        ):
            for kind in ("application/x-log", "application/xml", ""):
                assert await c.http_get("http://ok") == "plain log line\n"
                assert await c.http_post("http://ok", json={}) == "plain log line\n"
            kind = "application/octet-stream"
            assert await c.http_get("http://ok") == b"plain log line\n"
            assert await c.http_post("http://ok", json={}) == "plain log line\n"
