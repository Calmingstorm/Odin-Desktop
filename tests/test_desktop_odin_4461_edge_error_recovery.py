"""Odin #950: distinguish quota from a temporary refusal without exposing HTML."""

import pytest

from src.llm.errors import CodexThrottleError, LLMAuthError, LLMRateLimitError, LLMTransportError
from tests.test_edge_error_recovery import (
    HTML_PAGE,
    FakeResp,
    FakeSession,
    FakeSingleAuth,
    _client,
    _wire,
)

FULL_WINDOW = {
    "x-codex-primary-used-percent": "100",
    "x-codex-primary-window-minutes": "300",
    "x-codex-primary-reset-after-seconds": "120",
}


class TestDedicatedBranchesUnchanged:
    async def test_html_429_keeps_quota_semantics_clean_text(self, monkeypatch):
        auth = FakeSingleAuth()
        client = _client(max_retries=1, auth=auth)
        session = FakeSession([
            FakeResp(429, body=HTML_PAGE, headers={"Content-Type": "text/html", **FULL_WINDOW}),
        ])
        _wire(monkeypatch, client, session)

        with pytest.raises(LLMRateLimitError) as ei:
            await client._stream_request({"model": "m"})
        assert auth.limited is True
        msg = str(ei.value)
        assert "429" in msg
        assert "<html" not in msg.lower()

    async def test_html_429_without_full_window_is_a_clean_throttle(self, monkeypatch, caplog):
        auth = FakeSingleAuth()
        client = _client(max_retries=1, auth=auth)
        session = FakeSession([FakeResp(429, body=HTML_PAGE, headers={
            "Content-Type": "text/html", "Retry-After": "99999",
        })])
        _wire(monkeypatch, client, session)

        with pytest.raises(LLMRateLimitError) as ei:
            await client._stream_request({"model": "m"})
        assert session.calls == 1
        assert not auth.limited and client.breaker._failure_count == 0
        assert isinstance(ei.value, CodexThrottleError)
        for text in (str(ei.value), caplog.text):
            assert "<html" not in text.lower()
            assert "@everyone" not in text


class TestRaiseSiteInvariant:
    @pytest.mark.parametrize(
        ("status", "body", "exc_type"),
        [
            (401, b"<html>x</html>", LLMAuthError),
            (429, HTML_PAGE, LLMRateLimitError),
            (500, HTML_PAGE, LLMTransportError),
            (403, HTML_PAGE, LLMTransportError),
            (404, b"<!DOCTYPE html><html>nope</html>", LLMTransportError),
        ],
    )
    async def test_no_raised_message_contains_markup(self, monkeypatch, status, body, exc_type):
        auth = FakeSingleAuth()

        async def refresh_fails(stale_token=None):
            return False

        auth.force_refresh = refresh_fails
        client = _client(max_retries=1, auth=auth)
        headers = FULL_WINDOW if status == 429 else {}
        session = FakeSession([FakeResp(status, body=body, headers=headers)])
        _wire(monkeypatch, client, session)

        with pytest.raises(exc_type) as ei:
            await client._stream_request({"model": "m"})
        msg = str(ei.value).lower()
        assert "<html" not in msg
        assert "<!doctype" not in msg
