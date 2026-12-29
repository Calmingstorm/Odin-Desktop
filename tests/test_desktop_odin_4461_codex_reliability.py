"""Odin #950: breaker accounting for quota and throttling, and busy pool metrics."""

from types import SimpleNamespace

import pytest

from src.llm import errors
from tests.test_codex_reliability import TEXT_OK_SSE, FakeResp, FakeSession, _async_return, _client

QUOTA_BODY = b'{"error":{"type":"usage_limit_reached"}}'


async def test_terminal_429_records_single_breaker_failure(monkeypatch):
    client = _client(max_retries=1)
    session = FakeSession([FakeResp(429, body=QUOTA_BODY)])
    monkeypatch.setattr(client, "_get_session", lambda: _async_return(session))

    with pytest.raises(RuntimeError, match="429"):
        await client._stream_request({"model": "m"})

    assert client.breaker._failure_count == 1
    assert client.auth.limited is True


@pytest.mark.parametrize("max_retries", [0, 1, 3])
async def test_throttles_over_budget_do_not_bench_or_trip_breaker(monkeypatch, max_retries):
    client = _client(max_retries=max_retries)
    session = FakeSession([
        FakeResp(429, headers={"Retry-After": "99999"}) for _ in range(3)
    ] + [FakeResp(200, sse_lines=TEXT_OK_SSE)])
    monkeypatch.setattr(client, "_get_session", lambda: _async_return(session))

    for count in range(1, 4):
        with pytest.raises(errors.LLMRateLimitError) as exc:
            await client._stream_request({"model": "m"})
        assert session.calls == count  # no immediate retry or capped sleep
        assert client.auth.limited is False
        assert client.breaker._failure_count == 0
        assert isinstance(exc.value, errors.CodexThrottleError)
    assert client.breaker.state == "closed"
    assert await client._stream_request({"model": "m"}) == "hello"


def test_pool_metrics_count_busy_connections_not_idle_keepalives():
    client = _client()
    connector = SimpleNamespace(_acquired={object(), object()}, _conns={})
    client._session = SimpleNamespace(closed=False, connector=connector)
    assert client.get_pool_metrics()["http_pool_active_connections"] == 2
    connector._conns["host"] = list(connector._acquired)
    connector._acquired.clear()
    assert client.get_pool_metrics()["http_pool_active_connections"] == 0


async def test_retried_429_then_success_counts_once_and_resets(monkeypatch):
    client = _client(max_retries=2)
    session = FakeSession([
        FakeResp(429, body=QUOTA_BODY),
        FakeResp(200, sse_lines=TEXT_OK_SSE),
    ])
    monkeypatch.setattr(client, "_get_session", lambda: _async_return(session))

    text = await client._stream_request({"model": "m"})
    assert text == "hello"
    assert client.breaker._failure_count == 0
    assert client.auth.limited is True
