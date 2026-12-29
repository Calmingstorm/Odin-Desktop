"""Outbound webhook text through the profile reader and dispatcher, without delivery."""

from __future__ import annotations

import pytest

from src.desktop.integrations import IntegrationsService
from src.desktop.settings import SettingsService
from tests.test_desktop_odin_4410_settings_saves import profile, restarted, sent_back, text
from tests.test_desktop_settings import save

NAME = "${ODIN_HOOK_TEAM:-}"
BASE = "https://example.invalid/"
ADDRESS = BASE + "${ODIN_HOOK_PATH:-}"
VALUES = ("Ops: East", "#alerts", "0123", "", "East #2", "O'Brien", r"a\b", "one #two")


def bind(monkeypatch, value):
    for key in ("ODIN_HOOK_TEAM", "ODIN_HOOK_PATH"):
        if value is None:
            monkeypatch.delenv(key)
        else:
            monkeypatch.setenv(key, value)


@pytest.mark.parametrize("edit", [False, True])
async def test_webhook_text_after_each_restart(tmp_path, monkeypatch, edit):
    bind(monkeypatch, "Harbor")
    settings = profile(tmp_path)
    hooks = IntegrationsService(settings)
    fields = {"name": NAME, "url": ADDRESS}
    if edit:
        row = await hooks.handle("webhooks.outbound.save", {"name": "Office", "url": BASE})
        fields = sent_back(row, **fields)
    saved = await hooks.handle("webhooks.outbound.save", fields)
    assert (saved["name"], saved["url"]) == (NAME, ADDRESS)
    await hooks.close()
    await save(settings, "settings.set", [{"path": "timezone", "value": "Europe/Oslo"}])
    original = text(settings)
    assert NAME in original and ADDRESS in original and "Harbor" not in original

    for value in (*VALUES, '"quoted"', " edge ", None):
        bind(monkeypatch, value)
        config = restarted(settings)
        target, = config.outbound_webhooks.targets
        name, url = value or "", BASE + (value or "")
        assert (target.id, target.name, target.url) == (saved["id"], name, url)
        current = SettingsService(settings.paths, settings.secrets, config=config)
        fresh = IntegrationsService(current)
        await fresh.handle("webhooks.outbound.list", {})
        live, = fresh.dispatcher.list_webhooks()
        # An empty name still displays the public address, as on 1.13.1.
        assert (live.id, live.name, live.url) == (saved["id"], name or url, url)
        await fresh.close()
        assert text(settings) == original


@pytest.mark.parametrize("row", [
    f"name: {NAME}\n      url: '{ADDRESS}'",
    f"name: '{NAME}'\n      url: \"{ADDRESS}\"",
    f"name: |-  # label\n        {NAME}\n      url: {ADDRESS}",
    f"{{name: {NAME}, url: {ADDRESS}}}",
    f"{{name: '{NAME}', url: '{ADDRESS}'}}",
])
async def test_existing_webhook_needs_no_rewrite_and_remains_editable(tmp_path, monkeypatch, row):
    bind(monkeypatch, "Harbor")
    original = f"outbound_webhooks:\n  targets:\n    - {row}  # address\n# tail\n"
    settings = profile(tmp_path, original)
    for value in (*VALUES, None):
        bind(monkeypatch, value)
        target, = restarted(settings).outbound_webhooks.targets
        assert (target.name, target.url) == (value or "", BASE + (value or ""))
        assert text(settings) == original

    bind(monkeypatch, "East #2")
    current = SettingsService(settings.paths, settings.secrets, config=restarted(settings))
    hooks = IntegrationsService(current)
    shown, = (await hooks.handle("webhooks.outbound.list", {}))["webhooks"]
    receipt = await hooks.handle("webhooks.outbound.save", sent_back(shown, enabled=False))
    assert (receipt["name"], receipt["url"]) == (NAME, ADDRESS)
    assert "East" not in text(current) and "# address" in text(current)
    await hooks.handle("webhooks.outbound.save", sent_back(shown, name="Ops: " + NAME))
    await hooks.close()
    bind(monkeypatch, "O'Brien")
    target, = restarted(current).outbound_webhooks.targets
    assert (target.name, target.url) == ("Ops: O'Brien", BASE + "O'Brien")
    assert text(current).endswith("# tail\n")
    if "# label" in row:
        assert "# label" in text(current)


@pytest.mark.parametrize("comma", ["", ","])
async def test_delete_only_flow_webhook_keeps_comments(tmp_path, monkeypatch, comma):
    bind(monkeypatch, "Harbor")
    row = f"{{name: {NAME}, url: {ADDRESS}}}{comma}"
    original = ("outbound_webhooks:\n  targets: [ # head\n"
                f"    {row}  # keep, even here\n    # trailer\n  ]\n")
    settings = profile(tmp_path, original)
    hooks = IntegrationsService(settings)
    shown, = (await hooks.handle("webhooks.outbound.list", {}))["webhooks"]
    await hooks.handle("webhooks.outbound.delete", {"id": shown["id"]})
    await hooks.close()
    assert text(settings) == original.replace(row, "")
    assert not restarted(settings).outbound_webhooks.targets


async def test_webhook_identity_uses_the_same_bare_address_as_startup(tmp_path, monkeypatch):
    # Some old profiles quote the value in their env file, not in config.yml.
    monkeypatch.setenv("ODIN_HOOK_URL", f"'{BASE}office'")
    settings = profile(tmp_path, "outbound_webhooks:\n  targets:\n  - url: ${ODIN_HOOK_URL}\n")
    hooks = IntegrationsService(settings)
    row, = (await hooks.handle("webhooks.outbound.list", {}))["webhooks"]
    await hooks.handle("webhooks.outbound.save", sent_back(row, enabled=False))
    await hooks.close()
    target, = restarted(settings).outbound_webhooks.targets
    assert target.url == BASE + "office" and not target.enabled
    assert "url: ${ODIN_HOOK_URL}" in text(settings)


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("events", [
    "\n    - alert  # old\n    # between\n    - health  # kept",
    "\n      - health  # kept\n      # between\n      - alert  # old",
    " [alert, # old\n      # between\n      health # kept\n    ]",
])
async def test_webhook_events_keep_comments_when_shortened(tmp_path, events, newline):
    settings = profile(tmp_path)
    original = (f"outbound_webhooks:\n  targets:\n  - url: {BASE}\n    events:{events}\n"
                "    enabled: true  # switch\n# tail\n")
    path = settings.paths.config_file
    path.write_bytes(original.replace("\n", newline).encode())
    current = SettingsService(settings.paths, settings.secrets, config=restarted(settings))
    hooks = IntegrationsService(current)
    row, = (await hooks.handle("webhooks.outbound.list", {}))["webhooks"]
    for wanted in (["health"], []):
        await hooks.handle("webhooks.outbound.save", sent_back(row, events=wanted))
        assert restarted(current).outbound_webhooks.targets[0].events == wanted
        raw = path.read_bytes().decode()
        assert "\n" not in raw.replace(newline, "") and "\r\r" not in raw
        for comment in ("# old", "# between", "# kept", "# switch", "# tail"):
            assert raw.count(comment) == 1
    await hooks.close()
