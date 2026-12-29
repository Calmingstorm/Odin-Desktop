"""Odin #950: a full window is recorded against the serving account before refusal."""

import pytest

from src.llm.errors import LLMRateLimitError
from tests.test_codex_quota import _client_with_recorder, _headers
from tests.test_codex_reliability import FakeResp, FakeSession, _async_return


async def test_headers_recorded_before_status_handling_on_429(monkeypatch):
    client, recorder = _client_with_recorder(monkeypatch)
    client.max_retries = 1
    headers = _headers(**{
        "x-codex-primary-used-percent": "100",
        "x-codex-rate-limit-reached-type": "primary",
    })
    session = FakeSession([
        FakeResp(429, body=b'{"error":{"message":"slow down"}}', headers=headers),
    ])
    monkeypatch.setattr(client, "_get_session", lambda: _async_return(session))
    client.auth.get_access_token = lambda: _async_return("tok")

    marks = []

    async def mark(index):
        marks.append((index, len(recorder.calls)))

    monkeypatch.setattr(client, "_mark_limited", mark)
    with pytest.raises(LLMRateLimitError):
        await client._stream_request({"model": "m"})
    assert marks == [(0, 1)]
    assert recorder.calls[0][0] == "key:acct-9"
    assert recorder.calls[0][1]["x-codex-rate-limit-reached-type"] == "primary"
    assert client.breaker._failure_count == 1
