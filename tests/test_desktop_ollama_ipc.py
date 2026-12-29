"""A real provider lookup must not monopolize Desktop's publication lock."""

import asyncio
import socket
import uuid

import pytest

from tests import test_desktop_mail_dns
from tests.test_desktop_core_lifecycle import receive, request, send
from tests.test_ollama_lookup import SAVE, URL, Lookup

broker = test_desktop_mail_dns.broker


@pytest.mark.parametrize("method", [SAVE, "models.discover"])
async def test_lookup_allows_same_socket_status_and_publication(broker, monkeypatch, method):
    core, reader, writer = broker
    lookup = Lookup(None)
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    ident = str(uuid.uuid4())
    params = ({"expected_revision": core.settings.revision,
               "changes": [{"path": "ollama.base_url", "value": URL}]}
              if method == SAVE else {"provider": "ollama", "base_url": URL})
    try:
        await send(writer, {"t": "req", "id": ident, "method": method, "params": params})
        await asyncio.wait_for(lookup.started.wait(), 2)
        assert not core.store.connection.in_transaction
        assert (await request(reader, writer, "status.get", timeout=2))["ok"]
        assert (await request(reader, writer, "conversations.create", timeout=2))["ok"]
        assert str(core._published_seq) == core.events.high
        if method == SAVE:
            conflict = await request(reader, writer, "status.get", command_id=ident, timeout=2)
            assert conflict["error"]["code"] == "id_conflict"
    finally:
        lookup.release.set()
    response = await receive(reader, timeout=3)
    assert response["id"] == ident and not response["ok"]
    if method == SAVE:
        assert await request(reader, writer, method, params, command_id=ident) == response
        assert len(lookup.calls) == 1
