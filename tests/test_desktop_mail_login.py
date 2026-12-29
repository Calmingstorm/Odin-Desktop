"""Exercise mail checks through the authenticated profile, never a live account."""

from __future__ import annotations

import asyncio
import threading
import uuid

import pytest

from src.desktop import mail
from src.desktop.settings import SettingsService
from tests.test_desktop_core_lifecycle import connect, receive, request, send
from tests.test_desktop_management_core import connected as connected
from tests.test_desktop_management_core import no_network as no_network


@pytest.mark.parametrize("protocol,port", [("smtp", 465), ("smtp", 587), ("imap", 993)])
async def test_profile_login_keeps_drafts_private(connected, monkeypatch, protocol, port):
    service, reader, writer, backend, welcome = connected
    assert "integrations.email.test" in welcome["capabilities"]
    path = f"email.{protocol}"
    settings = service.management.settings
    saved = await request(reader, writer, "settings.set", {
        "expected_revision": settings.revision,
        "changes": [{"path": f"{path}.{key}", "value": value} for key, value in (
            ("host", "mail.example.invalid"), ("username", "test-user"), ("port", port),
        )],
    })
    assert saved["ok"], saved
    stored = " #sample: 0123 ${TEST_MAIL_VALUE} "
    draft = "unsaved test credential"
    assert (await request(reader, writer, "secrets.set", {
        "path": path + ".password", "value": stored,
    }))["ok"]
    original = service.paths.config_file.read_bytes()
    seen = []
    main = threading.get_ident()

    def login(kind, account, value, timeout, verify):
        assert threading.get_ident() != main
        assert (account.host, account.port, account.username) == (
            "mail.example.invalid", port, "test-user",
        )
        assert (timeout, verify) == (settings.config.email.connect_timeout_seconds, True)
        seen.append((kind, value))
        return value == draft

    monkeypatch.setattr(mail, "check_mail_login", login)
    params = {"protocol": protocol, "expected_revision": settings.revision}
    method = "integrations.email.test"
    for value in (None, "", draft):
        submitted = params if value is None else {**params, "password": value}
        ident = str(uuid.uuid4())
        result = await request(reader, writer, method, submitted, ident)
        assert result["result"] == {"accepted": value == draft}
        assert await request(reader, writer, method, submitted, ident) == result
    assert seen == [(protocol, stored), (protocol, stored), (protocol, draft)]
    assert service.paths.config_file.read_bytes() == original
    assert stored in backend.values.values() and draft not in backend.values.values()
    rows = service.store.connection.execute("SELECT binding,response FROM command_receipts")
    visible = str([tuple(row) for row in rows]) + str(original) + str(settings.schema())
    assert draft not in visible and stored not in visible
    restored = SettingsService(service.paths, settings.secrets)
    assert restored.hydrate_secrets()
    assert getattr(restored.config.email, protocol).password == stored


async def test_invalid_or_changed_targets_never_connect(connected, monkeypatch):
    service, reader, writer, _, _ = connected
    monkeypatch.setattr(mail, "check_mail_login", lambda *_: pytest.fail("unexpected login"))
    params = {"protocol": "smtp", "expected_revision": service.management.settings.revision}
    for extra in ({}, {"host": "elsewhere.invalid"}, {"password": 1}, {"protocol": "other"},
                  {"expected_revision": "stale", "password": "unsaved"}):
        result = await request(reader, writer, "integrations.email.test", {**params, **extra})
        expected = "stale_binding" if "expected_revision" in extra else "bad_request"
        assert result["error"]["code"] == expected


async def test_slow_login_does_not_hold_the_settings_or_status_queue(connected, monkeypatch):
    service, reader, writer, _, _ = connected
    started, release = threading.Event(), threading.Event()

    def login(*args):
        started.set()
        return release.wait(10)

    monkeypatch.setattr(mail, "check_mail_login", login)
    ident = str(uuid.uuid4())
    await send(writer, {"t": "req", "id": ident, "method": "integrations.email.test", "params": {
        "protocol": "smtp", "expected_revision": service.management.settings.revision,
        "password": "temporary draft",
    }})
    try:
        assert await asyncio.to_thread(started.wait, 5)
        assert (await request(reader, writer, "status.get", timeout=5))["ok"]
        assert (await request(reader, writer, "settings.schema", timeout=5))["ok"]
    finally:
        release.set()
    reply = await receive(reader)
    assert reply["id"] == ident and reply["result"] == {"accepted": True}


async def test_login_finishes_its_receipt_after_the_broker_disconnects(connected, monkeypatch):
    service, _, writer, _, _ = connected
    started, release = threading.Event(), threading.Event()
    attempts = []

    def login(*args):
        attempts.append(1)
        started.set()
        return release.wait(10)

    monkeypatch.setattr(mail, "check_mail_login", login)
    ident = str(uuid.uuid4())
    params = {"protocol": "smtp", "expected_revision": service.management.settings.revision,
              "password": "temporary draft"}
    method = "integrations.email.test"
    await send(writer, {"t": "req", "id": ident, "method": method, "params": params})
    retry = None
    try:
        assert await asyncio.to_thread(started.wait, 5)
        writer.close()
        await writer.wait_closed()
        async with asyncio.timeout(5):
            while service.server.connections:
                await asyncio.sleep(0.01)
        reader, retry, _ = await connect(service.server.socket_path)
        await send(retry, {"t": "req", "id": ident, "method": method, "params": params})
        assert (await request(reader, retry, "status.get", timeout=5))["ok"]
        release.set()
        reply = await receive(reader)
        assert reply["id"] == ident and reply["result"] == {"accepted": True}
        assert attempts == [1]
    finally:
        release.set()
        if retry is not None:
            retry.close()
            await retry.wait_closed()
