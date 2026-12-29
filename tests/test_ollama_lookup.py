"""Odin #939 on Desktop: both address checks and the actual catalogue request."""

import asyncio
import socket
import threading

import pytest
from aiohttp import web
from aiohttp.resolver import ThreadedResolver

from src.desktop.management import MethodError
from src.desktop.model_settings import ModelSettingsService
from tests import test_desktop_providers as providers

graph = providers.graph
SAVE = "providers.ollama.set"
URL = "http://ollama.test:11434"


class Lookup:
    """Gate only validation. Route the subsequent GET to the test server."""

    def __init__(self, addresses):
        self.addresses = addresses
        self.loop = asyncio.get_running_loop()
        self.started = asyncio.Event()
        self.release = threading.Event()
        self.calls = []

    def __call__(self, host, port, *args, **kwargs):
        assert host == "ollama.test"
        self.calls.append((port, threading.current_thread().name))
        if port is None:
            self.loop.call_soon_threadsafe(self.started.set)
            if threading.current_thread() is not threading.main_thread():
                assert self.release.wait(5)
            if self.addresses is None:
                raise socket.gaierror()
            addresses = self.addresses
        else:
            addresses = ["127.0.0.1"]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 0)) for ip in addresses]


@pytest.fixture
async def catalogue(monkeypatch):
    # Exercise the system resolver even on machines with optional aiodns installed.
    monkeypatch.setattr("src.dns.DefaultResolver", ThreadedResolver)
    seen = []

    async def tags(request):
        seen.append((request.path, request.headers.get("Authorization")))
        return web.json_response({"models": [{"name": "local"}]})

    app = web.Application()
    app.router.add_get("/api/tags", tags)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        yield runner.addresses[0][1], seen
    finally:
        await runner.cleanup()


@pytest.mark.parametrize("addresses", [
    ["127.0.0.1"], ["127.0.0.1", "8.8.8.8"], ["169.254.1.1"], [], None,
])
async def test_discover_during_lookup(graph, monkeypatch, catalogue, addresses):
    settings, _, owner, _ = graph
    models = ModelSettingsService(settings, provider=owner)
    port, seen = catalogue
    lookup = Lookup(addresses)
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    task = asyncio.create_task(models.handle("models.discover", {
        "provider": "ollama", "base_url": f"http://ollama.test:{port}/",
    }))
    try:
        await asyncio.wait_for(lookup.started.wait(), 2)
        assert not owner.provider_lock.locked()
        result = await asyncio.wait_for(models.handle("models.agents.get", {}), 2)
        assert result["model"] == settings.config.agents.model
        assert not task.done() and not seen
    finally:
        lookup.release.set()
    if addresses == ["127.0.0.1"]:
        assert await task == {"models": [{"name": "local"}]}
        assert seen == [("/api/tags", None)]
        assert [port_number for port_number, _ in lookup.calls] == [None, port]
    else:
        with pytest.raises(MethodError) as error:
            await task
        assert error.value.code == "bad_request" and "ollama.test" not in str(error.value)
        assert not seen and len(lookup.calls) == 1
    assert all(name.startswith("odin-dns") for _, name in lookup.calls)


@pytest.mark.parametrize("addresses", [
    ["127.0.0.1"], ["127.0.0.1", "8.8.8.8"], ["169.254.1.1"], [], None,
])
async def test_save_address_and_model_together(graph, monkeypatch, addresses):
    """The 1.13.1 provider form sends changed fields in one revision-bound save."""
    settings, _, owner, _ = graph
    before = settings.paths.config_file.read_bytes(), settings.revision
    monkeypatch.setenv("OLLAMA_TEST_URL", URL)
    lookup = Lookup(addresses)
    lookup.release.set()
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    save = providers.save(settings, SAVE, ("ollama.base_url", "${OLLAMA_TEST_URL}"),
                          ("ollama.model", "local"), ("ollama.enabled", True))
    try:
        if addresses == ["127.0.0.1"]:
            answer = await save
            assert answer["revision"] == settings.revision != before[1]
            assert settings.in_file("ollama.base_url") == "${OLLAMA_TEST_URL}"
            assert URL not in str(answer)
            assert owner.ollama.base_url == URL and owner.ollama.model == "local"
        else:
            with pytest.raises(MethodError) as error:
                await save
            assert error.value.code == "bad_request"
            assert str(error.value) == "ollama.base_url: must point to a local/private endpoint"
            assert (settings.paths.config_file.read_bytes(), settings.revision) == before
            assert owner.ollama is None
        assert len(lookup.calls) == 1
    finally:
        await owner.close()


@pytest.mark.parametrize(("method", "path", "value"), [
    (SAVE, "ollama.model", "new"), ("settings.set", "timezone", "Europe/Paris"),
    ("providers.codex.set", "openai_codex.request_timeout_seconds", 240),
])
async def test_saves_follow_submission_order_during_dns(graph, monkeypatch, method, path, value):
    settings, _, owner, _ = graph
    lookup = Lookup(["127.0.0.1"])
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    first = asyncio.create_task(providers.save(
        settings, SAVE, ("ollama.base_url", URL), ("ollama.model", "old"),
    ))
    try:
        await asyncio.wait_for(lookup.started.wait(), 2)
        assert not first.done() and not owner.provider_lock.locked()
        assert settings.config.ollama.base_url != URL
        second = asyncio.create_task(providers.save(settings, method, (path, value)))
        await asyncio.sleep(0)
        assert not second.done()
    finally:
        lookup.release.set()
    await first
    # A second client still editing the previous revision must refresh, not overwrite.
    with pytest.raises(MethodError) as error:
        await second
    assert error.value.code == "stale_binding"
    assert settings.config.ollama.model == "old"
    await providers.save(settings, method, (path, value))
    assert settings.in_file(path) == value
    assert settings.config.ollama.base_url == URL
    assert len(lookup.calls) == 1 and lookup.calls[0][1].startswith("odin-dns")
    await owner.close()
