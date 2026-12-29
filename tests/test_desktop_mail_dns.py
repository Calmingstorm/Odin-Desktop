"""A slow name server must not hold the Desktop broker's request queue (#939)."""

import asyncio
import socket
import threading
import uuid
from unittest.mock import AsyncMock

import pytest
from aiohttp.resolver import ThreadedResolver

from src.llm.types import LLMResponse, ToolCall
from tests.test_desktop_carry_4220_routes import tool_results
from tests.test_desktop_core_lifecycle import connect, receive, request, send
from tests.test_desktop_knowledge import _composed_core
from tests.test_desktop_request_core import settled

HOST = "docs.example.invalid"
URL = f"https://{HOST}/page"


@pytest.fixture
async def broker(tmp_path, monkeypatch):
    core, _, close = await _composed_core(tmp_path, monkeypatch)
    writer = None
    try:
        reader, writer, welcome = await connect(close.files[1])
        assert welcome["t"] == "welcome"
        yield core, reader, writer
    finally:
        if writer is not None:
            writer.close()
            await writer.wait_closed()
        await close()


@pytest.fixture
async def check_responsive(broker, monkeypatch):
    _, reader, writer = broker
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    finished = threading.Event()

    def lookup(host, port, *args, **kwargs):
        assert host == HOST
        loop.call_soon_threadsafe(started.set)
        release.wait(10)  # Bound a regression even if the loop itself stalls.
        finished.set()
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port or 0))]

    async def check(*, list_webhooks=False):
        try:
            await asyncio.wait_for(started.wait(), 5)
            if list_webhooks:
                listed = await request(reader, writer, "webhooks.outbound.list", timeout=5)
                assert listed["ok"] and listed["result"]["webhook_count"] == 1
            # Use the same socket and a dispatched read, not the transport's ping shortcut.
            status = await request(reader, writer, "status.get", timeout=5)
            assert status["ok"] and status["result"]["phase"] == "ready"
            assert not finished.is_set(), "Core did not answer until DNS finished"
        finally:
            release.set()

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    try:
        yield check
    finally:
        release.set()


@pytest.mark.parametrize("kind", ["url", "pdf"])
async def test_knowledge_import_does_not_block_core(broker, check_responsive, monkeypatch, kind):
    _, reader, writer = broker
    monkeypatch.setattr("src.runtime.pdf_resources.ensure_pdf", AsyncMock())
    ident = str(uuid.uuid4())
    await send(writer, {"t": "req", "id": ident, "method": "knowledge.import",
                        "params": {"items": [{"type": kind, "url": URL}]}})
    await check_responsive()
    reply = await receive(reader)
    assert reply["id"] == ident and reply["ok"], reply
    assert reply["result"]["failed"] == 1
    item, = reply["result"]["results"]
    assert item["source"] == URL and "blocked address" in item["error"]


async def test_webhook_test_does_not_block_core(broker, check_responsive, monkeypatch):
    core, reader, writer = broker
    # Exercise system DNS even on installations with the optional async resolver.
    monkeypatch.setattr("src.dns.DefaultResolver", ThreadedResolver)
    saved = await request(reader, writer, "webhooks.outbound.save", {
        "name": "Example", "url": URL, "expected_revision": core.settings.revision,
    })
    assert saved["ok"], saved
    ident = str(uuid.uuid4())
    await send(writer, {"t": "req", "id": ident, "method": "webhooks.outbound.test", "params": {
        "id": saved["result"]["id"], "expected_revision": core.settings.revision,
    }})
    await check_responsive(list_webhooks=True)
    reply = await receive(reader)
    assert reply["id"] == ident and reply["ok"], reply
    assert not reply["result"]["success"]
    assert "destination rejected" in reply["result"]["error"]


async def test_fetch_in_a_submitted_turn_does_not_block_core(broker, check_responsive):
    core, reader, writer = broker
    provider = core.engine.deps.llm_gateway.compatible_client
    provider.responses = [
        LLMResponse(tool_calls=[ToolCall("fetch", "fetch_url", {"url": URL})],
                    stop_reason="tool_use"),
        LLMResponse(text="That address was blocked."),
    ]
    created = await request(reader, writer, "conversations.create")
    sent = await request(reader, writer, "submission.send", {
        "conversation_id": created["result"]["conversation"]["id"],
        "client_submission_id": "slow-lookup", "text": f"Fetch {URL}",
    })
    assert sent["ok"], sent
    await check_responsive()
    await settled(core)
    result, = tool_results(provider)
    assert "URL targets a blocked address" in result


async def test_later_delete_waits_for_import_but_not_status(broker, monkeypatch):
    core, reader, writer = broker
    service = core.management.knowledge
    original = service._handle
    entered, release = asyncio.Event(), asyncio.Event()

    async def handle(method, params):
        if method == "knowledge.import":
            entered.set()
            await release.wait()
            return await original("knowledge.ingest", {"source": URL, "content": "new text"})
        return await original(method, params)

    monkeypatch.setattr(service, "_handle", handle)
    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    await send(writer, {"t": "req", "id": first, "method": "knowledge.import",
                        "params": {"items": [{"type": "url", "url": URL}]}})
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await send(writer, {"t": "req", "id": second, "method": "knowledge.delete",
                            "params": {"source": URL}})
        assert (await request(reader, writer, "status.get", timeout=5))["ok"]
    finally:
        release.set()
    replies = {reply["id"]: reply for reply in (await receive(reader), await receive(reader))}
    assert replies[first]["ok"] and replies[second]["ok"], replies
    assert not (await request(reader, writer, "knowledge.list"))["result"]
