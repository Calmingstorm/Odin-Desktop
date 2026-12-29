"""Odin #938 on Desktop: real Core IPC and shared catalog, offline ChatGPT and worker."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src import audio
from src.audio import _capability
from src.llm.types import LLMResponse
from src.tools.registry import TOOL_MAP
from src.tools.safe_fetch import SafeFetchResponse
from tests.test_analyze_audio_tool import bind
from tests.test_desktop_cache_session import WorkProvider, _send
from tests.test_desktop_codex_accounts import Device, credential
from tests.test_desktop_core_lifecycle import request
from tests.test_desktop_management_core import connected, no_network  # noqa: F401

IMAGE = "generate_image"
AUDIO = "analyze_audio"
SOUND = {"generate_audio", "audio_library"}
MEDIA = SOUND | {IMAGE, AUDIO}
OFF = "Codex is switched off."
NO_LOGIN = "No ChatGPT account is logged in."
IMAGE_OFF = "Native image generation is switched off."
OTHER_CHAT = "Audio input requires a Codex chat."
NO_WORKER = "The FFmpeg audio worker is unavailable."


@pytest.fixture
async def app(connected, monkeypatch, audio_worker_available):  # noqa: F811
    core, reader, writer, *_ = connected
    deps = core.engine.deps
    monkeypatch.setattr(deps.llm_gateway, "_probe_aux", AsyncMock(return_value=None))

    async def fetch(url, **kwargs):
        return SafeFetchResponse(200, {}, b"ID3\x04\x00" + bytes(range(256)), "audio/mpeg", url)

    monkeypatch.setattr("src.tools.safe_fetch.safe_fetch", fetch)

    async def call(method, **params):
        reply = await request(reader, writer, method, params)
        assert reply["ok"], reply
        return reply["result"]

    return SimpleNamespace(core=core, reader=reader, writer=writer, call=call, deps=deps,
                           gateway=deps.llm_gateway, catalog=deps.tool_catalog)


async def _login(app, account="first"):
    codex = app.core.management.codex
    codex.client = Device([credential(account)])
    begun = await app.call("codex.login.begin")
    codex._logins[begun["device_auth_id"]].next_poll = 0
    reply = await app.call("codex.login.poll", device_auth_id=begun["device_auth_id"],
                           user_code=begun["user_code"])
    assert reply["account_id"] == account


async def _switch(app, enabled):
    schema = await app.call("settings.schema")
    await app.call("providers.codex.set", expected_revision=schema["revision"],
                   changes=[{"path": "openai_codex.enabled", "value": enabled}])
    assert app.deps.get_config().openai_codex.enabled is enabled


async def _check_audio(app, expected):
    assert await audio.enabled_async(app.gateway.active_client) is expected
    authority = app.core.authority
    permissions = app.core.permissions
    owner = authority.authenticate_local(peer_uid=authority.owner_uid)
    token = permissions.set_request_owner(owner)
    try:
        result = await app.deps.tool_executor.execute(
            "fetch_url", {"url": "https://media.example/clip.mp3"}, user_id=authority.owner_id
        )
    finally:
        permissions.reset_request_owner(token)
    assert result.ok and "an audio file" in result.output
    assert (AUDIO in result.output) is expected


async def _check(app, *, common=None, image=None, listening=None, sound=None):
    # Read the offer first, before anything could refresh the operator inventory.
    names = [tool["name"] for tool in app.catalog.merged_definitions()]
    expected = {IMAGE: common or image, AUDIO: common or listening,
                **dict.fromkeys(SOUND, common or sound)}
    assert names == [name for name in TOOL_MAP if name in names]
    selector = app.deps.native_tools.owners["media"].image_selector
    assert selector.tool_available() is (expected[IMAGE] is None)
    await _check_audio(app, expected[AUDIO] is None)
    rows = {row["name"]: row for row in (await app.call("tools.list"))["tools"]}
    assert all("unavailable_reason" not in row for name, row in rows.items() if name not in MEDIA)
    for name, reason in expected.items():
        assert (name in names) is (reason is None)
        assert app.deps.native_tools.builtin_policy.is_available(name) is (reason is None)
        assert rows[name]["enabled"] is True
        if reason is None:
            assert rows[name]["state"] == "available"
            assert "unavailable_reason" not in rows[name]
        else:
            assert rows[name]["state"] == "unavailable"
            assert rows[name]["unavailable_reason"] == reason
    return names


async def test_fresh_install_login_and_rest_keep_registry_order(app):
    assert app.gateway.codex_client is None
    empty = await _check(app, common=NO_LOGIN)
    await _login(app)
    client = app.gateway.codex_client
    assert client is app.gateway.active_client and client.auth.is_configured()
    logged_in = await _check(app)
    assert [name for name in logged_in if name not in MEDIA] == empty
    warm = app.catalog.cached
    await client.auth.mark_current_limited()
    assert client.auth.describe_accounts()[0]["rate_limited"]
    assert await _check(app) == logged_in
    assert app.catalog.cached is warm and warm is not None


async def test_last_login_removed_and_replaced_on_the_same_client(app):
    await _login(app)
    client = app.gateway.active_client
    logged_in = await _check(app)
    warm = app.catalog.cached
    # Explicit keyring unlock can reload the same pool, with no provider publication.
    accounts = app.core.management.codex
    accounts.vault.write([])
    await accounts.refresh_pool_if_initialized()
    assert not client.auth.is_configured()
    await _check(app, common=NO_LOGIN)
    accounts.vault.write([credential("replacement")])
    await accounts.refresh_pool_if_initialized()
    assert app.gateway.active_client is client and client.auth.get_account_id() == "replacement"
    assert await _check(app) == logged_in
    assert app.catalog.cached is warm


async def test_llm_page_switch_replaces_the_client_under_a_warm_catalog(app):
    await _login(app)
    original = app.gateway.active_client
    before = await _check(app)
    await _switch(app, False)
    assert app.gateway.codex_client is None
    await _check(app, common=OFF)
    await _switch(app, True)
    assert app.gateway.active_client is not original
    assert not await audio.enabled_async(original)
    assert await _check(app) == before


async def test_chat_route_image_switch_and_worker_are_independent(app, monkeypatch):
    main = app.deps.get_config().llm_provider.model
    app.deps.get_config().ollama.enabled = True
    await app.call("models.main.set", model="ollama:local")
    assert app.gateway.active_client is app.gateway.ollama_client
    await _check(app, common=NO_LOGIN)
    await _login(app)
    await _check(app, listening=OTHER_CHAT)
    app.deps.get_config().image.openai.enabled = False
    await _check(app, image=IMAGE_OFF, listening=OTHER_CHAT)
    await app.call("models.main.set", model=main)
    await _check(app, image=IMAGE_OFF)
    app.deps.get_config().image.openai.enabled = True
    with monkeypatch.context() as patch:
        patch.setattr(_capability, "available", lambda: False)
        patch.setattr(_capability, "available_async", AsyncMock(return_value=False))
        await _check(app, listening=NO_WORKER)
    with monkeypatch.context() as patch:
        patch.setattr(app.catalog, "sound_available", lambda: False)
        await _check(app, sound="OpenAI Sound is unavailable.")
    await _check(app)


async def test_inventory_shows_only_the_first_applicable_reason(app):
    app.deps.get_config().image.openai.enabled = False
    await _check(app, common=NO_LOGIN)
    for enabled in (False, True):
        result = await app.call("tools.set_enabled", name=IMAGE, enabled=enabled)
        row = next(row for row in result["tools"] if row["name"] == IMAGE)
        assert row["state"] == ("unavailable" if enabled else "disabled")
        assert row.get("unavailable_reason") == (NO_LOGIN if enabled else None)
    cfg = app.deps.get_config()
    cfg.tools.disabled_tools = [IMAGE]
    cfg.tools.enabled = False
    rows = {row["name"]: row for row in (await app.call("tools.list"))["tools"]}
    assert rows[IMAGE]["state"] == "disabled"
    assert rows[AUDIO]["state"] == "global_disabled"
    assert all("unavailable_reason" not in row for row in rows.values())


async def test_hidden_names_stay_reserved_against_skills_and_mcp(app, monkeypatch):
    shadows = [{"name": name, "description": "shadow", "input_schema": {}} for name in MEDIA]
    monkeypatch.setattr(app.catalog.skill_manager, "get_tool_definitions", lambda: shadows)
    monkeypatch.setattr(app.catalog, "get_mcp_definitions", lambda: shadows)
    app.catalog.invalidate()
    await _check(app, common=NO_LOGIN)
    await _login(app)
    await _check(app)
    for tool in app.catalog.merged_definitions():
        if tool["name"] in MEDIA:
            assert tool["input_schema"] == TOOL_MAP[tool["name"]]["input_schema"]


async def test_non_codex_consumer_does_not_change_the_shared_catalog(app):
    await _login(app)
    before = await _check(app)
    with bind(audio.consumer_provider, "compat"):
        names = [tool["name"] for tool in app.catalog.merged_definitions()]
        assert names == [name for name in before if name != AUDIO]
        await _check_audio(app, False)
    assert await _check(app) == before


@pytest.mark.parametrize("surface", ["chat", "loop", "agent"])
async def test_next_request_tracks_the_same_login_on_each_surface(app, monkeypatch, surface):
    await _login(app)
    client = app.gateway.active_client
    app.deps.get_config().agents.model = app.deps.get_config().llm_provider.model
    provider = WorkProvider()
    offers = []

    async def respond(**kwargs):
        if surface == "chat":
            result = LLMResponse(text="Done.")
            kind = "chat"
        else:
            result = await provider.chat_with_tools(**kwargs)
            kind = provider.seen[-1][0]
        if kind == surface:
            offers.append([tool["name"] for tool in kwargs["tools"]])
        return result

    monkeypatch.setattr(client, "chat_with_tools", respond)
    monkeypatch.setattr(client, "chat", AsyncMock(return_value="COMPLETE"))

    async def offered():
        offers.clear()
        created = await app.call("conversations.create")
        cid = created["conversation"]["id"]
        await _send(app.reader, app.writer, app.core, cid, f"Start the {surface} work")
        if surface != "chat":
            work = (app.deps.agent_manager._agents if surface == "agent"
                    else app.deps.loop_manager._loops)
            await asyncio.wait_for(list(work.values())[-1]._task, 5)
        return offers[0]

    before = await offered()
    assert MEDIA <= set(before)
    # Keep the transport scripted so a request can still reach it with an empty pool.
    accounts = app.core.management.codex
    accounts.vault.write([])
    await accounts.refresh_pool_if_initialized()
    without = await offered()
    accounts.vault.write([credential("replacement")])
    await accounts.refresh_pool_if_initialized()
    assert await offered() == before
    assert without == [name for name in before if name not in MEDIA]


async def test_device_login_remove_and_relogin_recheck_stale_calls(app):
    await _login(app)
    before = await _check(app)
    await app.call("codex.accounts.remove", index=0)
    assert app.gateway.codex_client is None
    await _check(app, common=NO_LOGIN)
    for name in SOUND | {IMAGE}:
        result, _ = await app.deps.native_tools.dispatch(name, {}, message=object(),
            user_id=app.core.authority.owner_id, skill_file_delivery="send")
        assert not result.ok and result.error == "tool_unavailable"
    await _login(app, "replacement")
    assert await _check(app) == before
