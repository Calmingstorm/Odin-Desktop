"""Coverage for CodexChatClient conversion + auth adapters (RFC-006 P2 ≥85%).

Targets the pure request/response converters (internal → Codex Responses API
format), token estimation, the tool-cache, and the CodexAuthPool-vs-bare-auth
adapter branches. Network streaming is exercised separately where cheap.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from src.llm.openai_codex import CodexChatClient


class _BareAuth:
    """Minimal single-account auth (not a CodexAuthPool)."""

    def __init__(self):
        self.marked = False
        self.refreshed = False

    async def get_access_token(self):
        return "tok"

    def get_account_id(self):
        return "acct"

    def mark_rate_limited(self):
        self.marked = True

    async def mark_current_auth_failed(self):
        return False

    async def force_refresh(self, stale):
        self.refreshed = True
        return True


def _client(auth=None):
    return CodexChatClient(auth=auth or _BareAuth(), model="gpt-5.6-terra")


class _FakeContent:
    """Async byte-line iterator standing in for resp.content."""

    def __init__(self, lines):
        self._lines = [ln.encode() if isinstance(ln, str) else ln for ln in lines]

    def __aiter__(self):
        async def gen():
            for ln in self._lines:
                yield ln
        return gen()


class _FakeResp:
    def __init__(self, lines):
        self.content = _FakeContent(lines)


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event)}"


class TestKnownBadPairGuard:
    """Request-construction boundary (4 of 4): a KNOWN-incompatible
    model/effort pair raises LLMRequestError with NO HTTP attempt — the retry
    engine, account rotation, and capacity breaker never see a request that
    was never sent. This is the only boundary that can catch live-config
    drift: an agent holding a fixed model override while its non-overridden
    effort tracks live config (or vice versa)."""

    _TOOLS = [{"name": "t", "description": "d",
               "input_schema": {"type": "object", "properties": {}}}]
    _MSGS = [{"role": "user", "content": "hi"}]

    @staticmethod
    def _arm_transport(client):
        """Record any transport call — the guard must fire before either."""
        calls = []

        async def fake_chat_stream(body):
            calls.append(("chat", body))
            return "ok"

        async def fake_tool_stream(body):
            calls.append(("tools", body))
            return SimpleNamespace(text="ok", tool_calls=[], stop_reason="end")

        client._stream_request = fake_chat_stream
        client._stream_tool_request = fake_tool_stream
        return calls


    async def test_terra_none_reaches_the_wire_as_a_literal_effort(self):
        # gpt-6.1-terra serves "none" (probed 2026-10-26): no guard, no omission.
        client = CodexChatClient(auth=_BareAuth(), model="gpt-6.1-terra", reasoning_effort="none")
        calls = self._arm_transport(client)
        await client.chat(self._MSGS, "sys")
        await client.chat_with_tools(self._MSGS, "sys", self._TOOLS)
        assert [kind for kind, _body in calls] == ["chat", "tools"]
        for _kind, body in calls:
            assert body["model"] == "gpt-6.1-terra"
            assert body["reasoning"] == {"effort": "none"}

    @pytest.mark.parametrize("model", ["gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.2-sol"])
    async def test_gpt_6_3_and_6_2_none_never_reaches_the_wire_and_low_does(self, model):
        # Probed 2026-11-17 (both GPT-6.2 models) and 2026-12-11 (GPT-6.3 Astra):
        # each rejects "none" and serves low..max.
        from src.llm.errors import LLMRequestError

        client = CodexChatClient(auth=_BareAuth(), model=model, reasoning_effort="none")
        calls = self._arm_transport(client)
        with pytest.raises(LLMRequestError) as ei:
            await client.chat(self._MSGS, "sys")
        assert model in str(ei.value) and "'none'" in str(ei.value)
        with pytest.raises(LLMRequestError):
            await client.chat_with_tools(self._MSGS, "sys", self._TOOLS)
        assert calls == []
        client = CodexChatClient(auth=_BareAuth(), model=model, reasoning_effort="low")
        calls = self._arm_transport(client)
        await client.chat(self._MSGS, "sys")
        await client.chat_with_tools(self._MSGS, "sys", self._TOOLS)
        assert [kind for kind, _body in calls] == ["chat", "tools"]
        for _kind, body in calls:
            assert body["model"] == model
            assert body["reasoning"] == {"effort": "low"}


