"""Date-aware completion checks, including both local HTTP routes."""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from src.discord.completion import CLASSIFIER_SYSTEM_PROMPT, CompletionClassifier
from src.llm.auxiliary import AuxiliaryLLMClient
from src.llm.openai_codex import CodexChatClient


@pytest.mark.asyncio
async def test_judge_reads_local_date_and_timezone_on_every_check(monkeypatch):
    from src.discord import completion

    clock = datetime(2027, 1, 1, 4, 59, tzinfo=UTC)
    zone = "America/New_York"
    monkeypatch.setattr(completion, "datetime", SimpleNamespace(
        now=lambda tz: clock.astimezone(tz),
    ))
    client = SimpleNamespace(chat=AsyncMock(return_value="INCOMPLETE: missing artifact"))
    judge = CompletionClassifier(get_llm_client=lambda: client, get_timezone=lambda: zone)

    async def check(expected):
        verdict = await judge.classify("latest release", "Published yesterday", ["fetch_url"])
        assert verdict == (False, "missing artifact")
        kwargs = client.chat.await_args.kwargs
        assert kwargs["system"] == CLASSIFIER_SYSTEM_PROMPT
        assert kwargs["messages"][0]["content"] == (
            f"Current date: {expected}. "
            "Tools can return facts newer than your training, so a newer date, version or event "
            "alone is not evidence of fabrication.\n\n"
            "User's task: latest release\n\nTools called: fetch_url\n\n"
            "Assistant's response: Published yesterday"
        )

    await check("2026-12-31")
    clock = clock.replace(hour=5)
    await check("2027-01-01")
    zone = "America/Los_Angeles"
    await check("2026-12-31")
    zone = "Unknown/Zone"
    await check("2027-01-01")


class _JudgeTestAuth:
    async def get_access_token(self):
        return "test-only"

    def get_account_id(self):
        return None


@pytest.mark.asyncio
@pytest.mark.parametrize("aux_failure", ["none", "empty", "error"])
async def test_codex_judge_wire_bytes_except_date_context_auxiliary_and_fallback(
    monkeypatch, aux_failure,
):
    """Pin all HTTP request bytes except the new date context on both routes.

    SHA-256 constants were recorded from the 128-token-cap baseline before
    removing it. They include the prompt, input, ordering and JSON serialization.
    """
    from src.discord import completion
    from src.llm import openai_codex

    monkeypatch.setattr(completion, "datetime", SimpleNamespace(
        now=lambda tz: datetime(2027, 1, 2, tzinfo=tz),
    ))

    captured = []

    async def respond(request):
        captured.append(await request.read())
        if aux_failure == "error" and len(captured) == 1:
            return web.Response(status=400, text="invalid auxiliary request")
        result = "" if aux_failure == "empty" and len(captured) == 1 else "COMPLETE"
        event = {"type": "response.completed", "response": {
            "output": ([{"type": "message", "content": [{"text": result}]}]
                       if result else []),
        }}
        return web.Response(
            text=f"data: {json.dumps(event)}\n\ndata: [DONE]\n\n",
            content_type="text/event-stream",
        )

    app = web.Application()
    app.router.add_post("/responses", respond)
    async with TestServer(app) as server:
        monkeypatch.setattr(openai_codex, "CODEX_API_URL", str(server.make_url("/responses")))
        auxiliary_client = CodexChatClient(
            _JudgeTestAuth(), model="gpt-6-luna", reasoning_effort="high", max_retries=1,
        )
        primary_client = CodexChatClient(
            _JudgeTestAuth(), model="gpt-6-sol", reasoning_effort="medium", max_retries=1,
        )
        auxiliary = AuxiliaryLLMClient(auxiliary_client, primary_client)
        classifier = CompletionClassifier(
            get_llm_client=lambda: primary_client,
            get_auxiliary_llm_client=lambda: auxiliary,
        )
        try:
            assert await classifier.classify("finish this", "done", ["run_command"]) == (True, "")
        finally:
            await auxiliary_client.close()
            await primary_client.close()

    prefix = (
        b"Current date: 2027-01-02. Tools can return facts newer than your training, so a newer "
        b"date, version or event alone is not evidence of fabrication.\\n\\n"
    )
    assert all(body.count(prefix) == 1 for body in captured)
    assert [hashlib.sha256(body.replace(prefix, b"")).hexdigest() for body in captured] == (
        ["a9ac2b229cb52b4e62e8293bf9d0e3a75133fd5354c08f849f48f83a4a8689e6",
         "6c21e5c550a70cd5dd7c2c1299ea81d56c6a8ec94f2606c9f3e770f9eaed323a"]
        if aux_failure != "none" else
        ["a9ac2b229cb52b4e62e8293bf9d0e3a75133fd5354c08f849f48f83a4a8689e6"]
    )
    assert all("max_tokens" not in json.loads(body) for body in captured)
