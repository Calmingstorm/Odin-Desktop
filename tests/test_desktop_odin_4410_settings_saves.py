"""Odin 4.37.0-4.41.0's settings saves (#811, #828) through the methods the app calls.

Odin's suites (tests/test_config_save_startup.py, tests/test_compatible_endpoint_save.py) drive
his web API. These drive Desktop's settings, agents, webhook and MCP owners over the same writer:
what a save puts in force must be what the next start reads.
"""

from __future__ import annotations

import os
import uuid

import pytest
import yaml

from src.config import persistence, schema
from src.config.webhook_text import WebhookTextPatch
from src.desktop.authority import OwnerAuthority
from src.desktop.integrations import (
    IntegrationsService,
    _runtime_id,
    _runtime_ids,
    _secret_name,
    _url_secret_name,
)
from src.desktop.management import MethodError
from src.desktop.mcp import MCPService, _secret_path
from src.desktop.model_settings import ModelSettingsService
from src.desktop.paths import ProfilePaths
from src.desktop.provisioning import ensure_profile
from src.desktop.secrets import ProfileSecretStore
from src.desktop.settings import SettingsService, saved_settings
from src.llm import system_prompt
from src.llm.compatible_presets import HOSTED_PROVIDER_PRESETS
from src.reasoning import compatible_reasoning_dialect
from src.tools.mcp import MCPManager
from tests.test_desktop_core_lifecycle import connect, request
from tests.test_desktop_core_lifecycle import profile as core_profile
from tests.test_desktop_mcp import StubConnection, harness  # noqa: F401 - shared fixture
from tests.test_desktop_mcp import save as save_mcp
from tests.test_desktop_request_core import Provider
from tests.test_desktop_request_core import service as core_service
from tests.test_desktop_settings import MemoryKeyring, save

ORIGINAL = "# preserved\npersonality:\n  custom_name: Odin\n"
COMPAT = "providers.compat.set"


def profile(tmp_path, text=ORIGINAL):
    paths = ProfilePaths.from_xdg(home=tmp_path, environ={})
    OwnerAuthority(paths)  # a profile has its identity before it has settings
    paths.config_file.write_text(text)
    service = SettingsService(paths, ProfileSecretStore(paths, backend=MemoryKeyring()),
                              config=ensure_profile(paths))
    for method in ("providers.codex.set", "providers.ollama.set", COMPAT, "runtime.reload"):
        service.owners[method] = lambda *args: True
    return service


@pytest.fixture(autouse=True)
def presets(monkeypatch):
    monkeypatch.delenv("ODIN_828_ABSENT", raising=False)
    saved = dict(system_prompt._USER_PRESETS)
    yield
    system_prompt.register_user_presets(saved)


@pytest.fixture
def service(tmp_path):
    return profile(tmp_path)


def text(service):
    return service.paths.config_file.read_text()


def restarted(service):
    """The settings the app's next start reads from this profile, by that start's own code."""
    return ensure_profile(service.paths)


def endpoint(preset):
    return {"preset": preset, "base_url": HOSTED_PROVIDER_PRESETS[preset]["base_url"]}


async def test_a_reference_takes_effect_at_once_and_stays_as_typed(service, monkeypatch):
    monkeypatch.setenv("ODIN_828_LABEL", "Harbor")
    await save(service, "settings.set", [
        {"path": "personality.custom_name", "value": "${ODIN_828_LABEL} office"},
        {"path": "timezone", "value": "${ODIN_828_ABSENT:-Europe/Oslo}"},
        {"path": "computer.open_app_allowlist",
         "value": ["${ODIN_828_ABSENT:-org.example.Editor.desktop}"]},
    ])
    assert service.config.personality.custom_name == "Harbor office"
    assert service.config.timezone == "Europe/Oslo"
    assert service.config.computer.open_app_allowlist == ["org.example.Editor.desktop"]
    assert service.config == restarted(service)
    # A later save of something else leaves the references alone, live and on disk.
    await save(service, "settings.set", [{"path": "browser.enabled", "value": True}])
    written = text(service)
    assert "# preserved" in written and "Harbor" not in written
    assert "${ODIN_828_LABEL} office" in written and "${ODIN_828_ABSENT:-Europe/Oslo}" in written
    assert "${ODIN_828_ABSENT:-org.example.Editor.desktop}" in written
    assert service.config == restarted(service)


@pytest.mark.parametrize("method, path, value", [
    ("settings.set", "timezone", "${ODIN_828_ABSENT}"),
    ("settings.set", "personality.custom_name", "${ODIN_828_ABSENT}"),
    ("providers.ollama.set", "ollama.model", "${ODIN_828_ABSENT}"),
    (COMPAT, "openai_compatible.model", "${ODIN_828_ABSENT}"),
    # Even a reference with a value must not rename a mapping key.
    ("tools.timeouts.set", "tools.tool_timeouts", {"${ODIN_828_ABSENT:-example}": 60}),
])
async def test_a_reference_that_cannot_be_read_saves_nothing(service, method, path, value):
    before = service.config.model_copy(deep=True)
    with pytest.raises(MethodError, match="names an environment variable") as error:
        if method in service.METHODS:
            await save(service, method, [{"path": path, "value": value}])
        else:
            service.save_changes([(tuple(path.split(".")), value)], method=method)
    assert error.value.code == "bad_request" and path in str(error.value)
    assert text(service) == ORIGINAL and service.config == before


async def test_an_invalid_value_behind_a_reference_is_never_shown(service, monkeypatch):
    monkeypatch.setenv("ODIN_828_LEVEL", "private-invalid-level")
    with pytest.raises(MethodError, match="logging.level: not valid") as error:
        await save(service, "settings.set", [
            {"path": "logging.level", "value": "${ODIN_828_LEVEL}"}])
    assert "private-invalid-level" not in str(error.value)
    # What the owner typed is still named as before.
    with pytest.raises(MethodError, match="logging.level: .*'typed-level'"):
        await save(service, "settings.set", [{"path": "logging.level", "value": "typed-level"}])
    assert text(service) == ORIGINAL


async def test_agents_settings_follow_the_same_rules(service, monkeypatch):
    agents = ModelSettingsService(service)
    for params in (
        {"model": "${ODIN_828_ABSENT}"},
        # Both entries are one model, so the reference would be dropped without a word.
        {"auto_model_allowlist": ["gpt-5.6-sol", {"model": "${ODIN_828_ABSENT:-gpt-5.6-sol}"}]},
    ):
        with pytest.raises(MethodError):
            await agents.handle("models.agents.set", params)
        assert text(service) == ORIGINAL
    saved = await agents.handle("models.agents.set", {
        "auto_model_allowlist": ["gpt-5.6-sol", {"model": "gpt-5.6-sol"}]})
    assert saved["auto_model_allowlist"] == ["gpt-5.6-sol"]
    monkeypatch.setenv("ODIN_828_MODEL", "gpt-5.6-sol")
    assert (await agents.handle(
        "models.agents.set", {"model": "${ODIN_828_MODEL}"}))["model"] == "gpt-5.6-sol"
    assert yaml.safe_load(text(service))["agents"] == {
        "auto_model_allowlist": ["gpt-5.6-sol"], "model": "${ODIN_828_MODEL}"}
    assert restarted(service).agents == service.config.agents


async def test_a_key_the_save_respells_keeps_its_reference(service, monkeypatch):
    monkeypatch.setenv("PR_NAME", "private-fixture-hint")
    monkeypatch.setenv("PR_PIN", "private-fixture-pin")
    await ModelSettingsService(service).handle("models.agents.set", {
        "model_selection_hints": {"compat: deepseek-v4-flash": "${PR_NAME}"}})
    await save(service, COMPAT, [{"path": "openai_compatible.openrouter.model_pins",
                                  "value": {" vendor/model ": "${PR_PIN}"}}])
    written = yaml.safe_load(text(service))
    assert written["agents"]["model_selection_hints"] == {"compat:deepseek-v4-flash": "${PR_NAME}"}
    assert written["openai_compatible"]["openrouter"]["model_pins"] == {
        "vendor/model": "${PR_PIN}"}
    assert "private-fixture" not in text(service)
    assert service.config.agents.model_selection_hints == {
        "compat:deepseek-v4-flash": "private-fixture-hint"}
    assert service.config.openai_compatible.openrouter.model_pins == {
        "vendor/model": "private-fixture-pin"}
    assert restarted(service) == service.config


async def test_a_personality_keeps_its_reference_through_later_saves(service, monkeypatch):
    monkeypatch.setenv("ODIN_828_IDENTITY", "fixture-identity")
    people = ModelSettingsService(service)
    with pytest.raises(MethodError):
        await people.handle("personality.presets.save",
                            {"name": "local", "identity": "${ODIN_828_ABSENT}"})
    assert text(service) == ORIGINAL
    await people.handle("personality.presets.save",
                        {"name": "local", "identity": "${ODIN_828_IDENTITY}"})
    await people.handle("personality.set", {"preset": "local"})
    assert service.config.personality.user_presets["local"].identity == "fixture-identity"
    assert "${ODIN_828_IDENTITY}" in text(service) and "fixture-identity" not in text(service)
    assert restarted(service).personality == service.config.personality


PROFILES = "openai_compatible.model_profiles"
LOCAL = {"total_window_tokens": 8000, "max_output_tokens": 2000}


@pytest.mark.parametrize("saved, change, names", [
    # Nothing in the file: both shipped profiles are in force.
    (None, {"path": f"{PROFILES}.deepseek-v4-flash.max_output_tokens", "value": 2000}, "FP"),
    (None, {"path": f"{PROFILES}.deepseek-v4-flash.supports_thinking_mode", "delete": True}, "FP"),
    (None, {"path": f"{PROFILES}.deepseek-v4-flash", "delete": True}, "P"),
    (None, {"path": f"{PROFILES}.local", "value": LOCAL}, "FPL"),
    (None, {"path": PROFILES, "value": {"local": LOCAL}}, "L"),
    (None, {"path": PROFILES, "value": {}}, ""),
    # A map in the file is all there is, whatever else is saved.
    ({"local": LOCAL}, {"path": "openai_compatible.max_tokens", "value": 2000}, "L"),
    ({"local": LOCAL}, {"path": f"{PROFILES}.local", "delete": True}, ""),
    ({"local": LOCAL}, {"path": PROFILES, "delete": True}, "FP"),
    ({}, {"path": "openai_compatible.max_tokens", "value": 2000}, ""),
])
async def test_model_profiles_in_force_are_those_of_the_next_start(
    tmp_path, saved, change, names
):
    section = {} if saved is None else {"openai_compatible": {"model_profiles": saved}}
    service = profile(tmp_path, ORIGINAL + (yaml.safe_dump(section) if section else ""))
    expected = {{"F": "deepseek-v4-flash", "P": "deepseek-v4-pro", "L": "local"}[letter]
                for letter in names}
    await save(service, COMPAT, [change])
    live = service.config.openai_compatible.model_profiles
    assert set(live) == expected
    assert restarted(service).openai_compatible.model_profiles == live
    await service.reload()
    assert service.config.openai_compatible.model_profiles == live


@pytest.mark.parametrize("value", [{"gpt-5.6-luna": 600_000}, {}])
async def test_a_budget_saved_under_its_current_name_replaces_the_alias(tmp_path, value):
    service = profile(tmp_path, "openai_codex:\n  context_budget_overrides:\n"
                                "    codex-auto-review: 500000 # prior override\n")
    await save(service, "providers.codex.set", [
        {"path": "openai_codex.context_budget_overrides", "value": value}])
    assert service.config.openai_codex.context_budget_overrides == value
    assert restarted(service).openai_codex.context_budget_overrides == value


async def test_an_effort_nobody_set_is_still_unset_after_other_saves(service):
    def is_set(config):
        return "reasoning_effort" in config.openai_compatible.model_fields_set

    await save(service, "settings.set", [{"path": "personality.custom_name", "value": "Other"}])
    await save(service, COMPAT, [{"path": "openai_compatible.model", "value": "deepseek-v4-pro"}])
    assert not is_set(service.config) and not is_set(restarted(service))
    path = "openai_compatible.reasoning_effort"
    await save(service, COMPAT, [{"path": path, "value": "high"}])
    assert is_set(service.config) and is_set(restarted(service))
    await save(service, COMPAT, [{"path": path, "delete": True}])
    assert not is_set(service.config) and not is_set(restarted(service))
    assert "reasoning_effort" not in yaml.safe_load(text(service))["openai_compatible"]


@pytest.mark.parametrize("old, new, dialect", [
    ("deepseek", "dashscope", "qwen_legacy"),
    ("deepseek", "openrouter", "openrouter_reasoning"),
    ("openrouter", "deepseek", "thinking_type"),
])
@pytest.mark.parametrize("url_only", [False, True])
async def test_another_endpoint_brings_its_preset_and_protocol(
    tmp_path, old, new, dialect, url_only
):
    service = profile(tmp_path, yaml.safe_dump({"openai_compatible": endpoint(old)}))
    seen = []
    service.owners[COMPAT] = lambda candidate, previous, changes: seen.append(
        candidate.openai_compatible.model_copy(deep=True))
    changes = [{"path": "openai_compatible.base_url", "value": endpoint(new)["base_url"] + "/"}]
    if not url_only:
        changes.append({"path": "openai_compatible.preset", "value": new})
    await save(service, COMPAT, changes)
    live = service.config.openai_compatible
    assert (live.preset, live.base_url) == (new, endpoint(new)["base_url"])
    assert compatible_reasoning_dialect(live) == dialect
    assert seen == [live] == [restarted(service).openai_compatible]


async def test_an_endpoint_the_agents_cannot_use_is_refused_before_its_owner(tmp_path):
    entry = {"model": "compat:deepseek-v4-flash", "thinking_mode": "enabled"}
    service = profile(tmp_path, yaml.safe_dump({
        "openai_compatible": endpoint("deepseek"), "agents": {"auto_model_allowlist": [entry]}}))
    calls, before = [], text(service)
    service.owners[COMPAT] = lambda *args: calls.append(args)
    with pytest.raises(MethodError) as error:
        await save(service, COMPAT, [
            {"path": "openai_compatible.base_url", "value": endpoint("openrouter")["base_url"]},
            {"path": "openai_compatible.enabled", "value": False}])
    message = str(error.value)
    assert entry["model"] in message
    assert "thinking_mode" in message and "reasoning_effort" in message
    assert text(service) == before and not calls
    assert service.config.openai_compatible.preset == "deepseek"


async def test_an_endpoint_its_owner_refuses_gives_the_old_protocol_back(tmp_path):
    service = profile(tmp_path, yaml.safe_dump({"openai_compatible": {
        **endpoint("deepseek"), "enabled": True, "reasoning_dialect": "none"}}))
    seen = []

    def refused(candidate, previous, changes):
        seen.append(compatible_reasoning_dialect(candidate.openai_compatible))
        return False

    service.owners[COMPAT] = refused
    with pytest.raises(MethodError, match="restored"):
        await save(service, COMPAT, [
            {"path": f"openai_compatible.{key}", "value": value}
            for key, value in endpoint("openrouter").items()])
    assert seen == ["openrouter_reasoning"]
    assert service.config.openai_compatible.reasoning_dialect == "none"
    assert restarted(service) == service.config


async def test_a_leftover_odin_section_does_not_stop_a_save(tmp_path):
    service = profile(tmp_path, "discord:\n  token: fixture\n  channels: ['1']\n" + ORIGINAL)
    await save(service, "settings.set", [{"path": "timezone", "value": "Europe/Oslo"}])
    assert service.config.timezone == restarted(service).timezone == "Europe/Oslo"
    assert yaml.safe_load(text(service))["discord"] == {"token": "fixture", "channels": ["1"]}


async def test_a_save_that_would_break_the_next_start_is_refused(service):
    """The file was edited by hand while the app ran, so the running settings alone look fine."""
    edited = ORIGINAL + (
        "agents:\n  auto_model_allowlist:\n"
        "    - {model: 'compat:deepseek-v4-flash', thinking_mode: enabled}\n"
    )
    service.paths.config_file.write_text(edited)
    before = service.config
    with pytest.raises(MethodError):
        await save(service, COMPAT, [
            {"path": "openai_compatible.base_url", "value": endpoint("openrouter")["base_url"]}])
    assert text(service) == edited and service.config is before


async def test_a_stored_credential_leaves_only_its_own_field(service):
    """The credential moves to the keyring; the row it belongs to stays in the file."""
    service.save_changes([(("webhook", "triggers", "one", "source"), "generic")])
    await service.handle("secrets.set", {"path": "webhook.triggers.one.secret",
                                         "value": "temporary-webhook-credential"})
    assert yaml.safe_load(text(service))["webhook"]["triggers"] == {"one": {"source": "generic"}}


async def test_the_apps_odin_may_open_are_a_short_list_of_exact_ids(service):
    path = "computer.open_app_allowlist"
    result = await save(service, "settings.set", [
        {"path": path, "value": ["org.example.Editor.desktop"]}])
    assert result["fields"][0]["pending_restart"]
    for value in ([f"app{n}.desktop" for n in range(65)], ["/usr/bin/xterm"], "one.desktop",
                  ["one.desktop", "one.desktop"], ["*", "one.desktop"]):
        with pytest.raises(MethodError, match=path):
            await save(service, "settings.set", [{"path": path, "value": value}])
    assert restarted(service).computer.open_app_allowlist == ["org.example.Editor.desktop"]


async def test_adding_an_entry_leaves_the_others_as_they_are_in_the_file(tmp_path, monkeypatch):
    """The page sends a whole list or map back, with what its references stand for."""
    monkeypatch.setenv("ODIN_828_APP", "private-fixture.desktop")
    monkeypatch.setenv("ODIN_828_MODEL", "gpt-5.6-sol")
    monkeypatch.setenv("ODIN_828_HINT", "private-fixture-hint")
    service = profile(tmp_path, ORIGINAL + """\
computer:
  open_app_allowlist: [first.desktop, "${ODIN_828_APP}"]
agents:
  auto_model_allowlist:
    - {model: "${ODIN_828_MODEL}", reasoning_effort: high}
    - gpt-5.6-luna
  model_selection_hints: {gpt-5.6-luna: "${ODIN_828_HINT}"}
""")
    apps = service.config.computer.open_app_allowlist
    await save(service, "settings.set", [
        {"path": "computer.open_app_allowlist", "value": ["other.desktop", *reversed(apps)]}])
    agents = service.config.agents.model_dump(mode="json")
    await ModelSettingsService(service).handle("models.agents.set", {
        "auto_model_allowlist": ["gpt-5.6-terra", *agents["auto_model_allowlist"]],
        "model_selection_hints": {**agents["model_selection_hints"], "gpt-5.6-terra": "typed"}})
    written = yaml.safe_load(text(service))
    assert written["computer"]["open_app_allowlist"] == [
        "other.desktop", "${ODIN_828_APP}", "first.desktop"]
    assert written["agents"]["auto_model_allowlist"][0] == "gpt-5.6-terra"
    assert written["agents"]["auto_model_allowlist"][1]["model"] == "${ODIN_828_MODEL}"
    assert written["agents"]["auto_model_allowlist"][1]["reasoning_effort"] == "high"
    assert written["agents"]["model_selection_hints"] == {
        "gpt-5.6-luna": "${ODIN_828_HINT}", "gpt-5.6-terra": "typed"}
    assert "private-fixture" not in text(service)
    assert restarted(service) == service.config


async def test_a_refusal_does_not_show_what_a_saved_variable_holds(tmp_path, monkeypatch):
    """The endpoint is what is saved; the reason is about a model the file has as a reference."""
    monkeypatch.setenv("ODIN_828_MODEL", "compat: private-fixture-id")
    service = profile(tmp_path, yaml.safe_dump({"openai_compatible": endpoint("deepseek")}) + (
        "agents:\n  auto_model_allowlist:\n"
        '    - {model: "${ODIN_828_MODEL}", thinking_mode: enabled}\n'))
    before = text(service)
    with pytest.raises(MethodError, match="base_url: not valid with what a variable") as error:
        await save(service, COMPAT, [
            {"path": "openai_compatible.base_url", "value": endpoint("openrouter")["base_url"]}])
    assert "private-fixture-id" not in str(error.value) and text(service) == before
    # A reason that has nothing to do with the variable is still given.
    with pytest.raises(MethodError, match="logging.level: .*'typed-level'"):
        await save(service, "settings.set", [{"path": "logging.level", "value": "typed-level"}])


async def test_a_reload_and_the_first_run_check_read_references_too(service, monkeypatch, caplog):
    monkeypatch.setenv("ODIN_828_LABEL", "Harbor")
    service.paths.config_file.write_text(
        'typo: 1\npersonality:\n  custom_name: "${ODIN_828_LABEL}"\n')
    await service.reload()
    assert service.config.personality.custom_name == "Harbor"
    caplog.clear()
    assert saved_settings(service.paths, warn=False) == {"personality": {"custom_name": "Harbor"}}
    assert not caplog.records
    assert saved_settings(service.paths) == {"personality": {"custom_name": "Harbor"}}
    assert "typo" in caplog.text


async def test_an_outbound_webhook_saves_changes_and_deletes(service, monkeypatch):
    """Through the real settings owner, whose rows carry markers nobody has set yet."""
    monkeypatch.setenv("ODIN_828_NAME", "two\n        words")
    hooks = IntegrationsService(service)
    row = await hooks.handle("webhooks.outbound.save", {
        "name": "${ODIN_828_ABSENT:-office}", "url": "https://example.invalid/hook",
        "secret": "fixture-signing-value"})
    assert "fixture-signing-value" not in text(service)
    assert [t.name for t in service.config.outbound_webhooks.targets] == ["office"]
    assert "${ODIN_828_ABSENT:-office}" in text(service)
    # Even a line break in the variable is text, not YAML indentation.
    saved = await hooks.handle("webhooks.outbound.save", {
        "id": row["id"], "name": "${ODIN_828_NAME}"})
    assert saved["name"] == "${ODIN_828_NAME}" and "two" not in text(service)
    assert restarted(service).outbound_webhooks.targets[0].name == "two\n        words"
    await hooks.handle("webhooks.outbound.save", {
        "id": row["id"], "name": "${ODIN_828_ABSENT:-off}"})
    assert service.config.outbound_webhooks.targets[0].name == "off"
    # Another variable that reads the same today is still a change.
    await hooks.handle("webhooks.outbound.save", {
        "id": row["id"], "name": "${ODIN_828_OTHER:-off}"})
    assert "${ODIN_828_OTHER:-off}" in text(service)
    assert restarted(service).outbound_webhooks == service.config.outbound_webhooks
    await hooks.handle("webhooks.outbound.delete", {"id": row["id"]})
    assert not service.config.outbound_webhooks.targets
    assert not restarted(service).outbound_webhooks.targets


def targets(service):
    return yaml.safe_load(text(service))["outbound_webhooks"]["targets"]


def sent_back(row, **changes):
    """What the app's form sends for an edit: every field of the row it was given but the
    address and the signing key."""
    return {"id": row["id"], **{field: row[field] for field in (
        "name", "events", "enabled", "scrub_secrets", "verify_ssl")}, **changes}


async def deliveries(service):
    """The addresses a webhook owner started from this profile would deliver to."""
    settings = SettingsService(service.paths, service.secrets, config=restarted(service))
    hooks = IntegrationsService(settings)
    status = await hooks.handle("webhooks.outbound.list", {})
    assert not status.get("skipped_webhooks")
    return [target.url for target in hooks.dispatcher.list_webhooks()]


@pytest.mark.parametrize("hand_written", [False, True])
async def test_a_webhooks_references_outlive_edits_to_it_and_to_others(
    tmp_path, monkeypatch, hand_written
):
    monkeypatch.setenv("ODIN_828_PATH", "private-fixture-path")
    monkeypatch.setenv("ODIN_828_NAME", "Harbor office")
    row = {"name": "${ODIN_828_NAME}", "url": "https://example.invalid/${ODIN_828_PATH}"}
    service = profile(tmp_path, ORIGINAL + (  # by hand there is no id: the address is one
        yaml.safe_dump({"outbound_webhooks": {"targets": [row]}}) if hand_written else ""))
    hooks = IntegrationsService(service)
    if not hand_written:
        await hooks.handle("webhooks.outbound.save", row)
    first = (await hooks.handle("webhooks.outbound.list", {}))["webhooks"][0]
    assert first["name"] == "Harbor office"
    second = await hooks.handle("webhooks.outbound.save", {
        "name": "second", "url": "https://example.invalid/second"})
    await hooks.handle("webhooks.outbound.save", sent_back(first, enabled=False))
    assert [(saved["name"], saved["url"]) for saved in targets(service)] == [
        (row["name"], row["url"]), ("second", "https://example.invalid/second")]
    assert targets(service)[0]["enabled"] is False
    await hooks.handle("webhooks.outbound.delete", {"id": second["id"]})
    assert [(saved["name"], saved["url"]) for saved in targets(service)] == [
        (row["name"], row["url"])]
    assert "private-fixture-path" not in text(service) and "Harbor" not in text(service)
    assert restarted(service).outbound_webhooks == service.config.outbound_webhooks
    assert await deliveries(service) == ["https://example.invalid/private-fixture-path"]


async def test_no_save_leaves_what_a_variable_holds_on_disk(tmp_path, monkeypatch):
    """Not in the answer either: it is stored, for the same command sent again."""
    for name in ("PATH", "QUERY", "PASS", "NAME", "HOST", "KEY", "LABEL", "HINT"):
        monkeypatch.setenv(f"ODIN_828_{name}", f"held-{name.lower()}")
    paths, socket, token = core_profile(tmp_path)
    core = core_service(paths, socket, token, Provider())
    core._secret_backend = MemoryKeyring()
    shutdown, keep_open = os.pipe()
    writer = None

    async def call(method, **params):
        if not method.endswith(".list"):
            params["expected_revision"] = core.settings.revision
        answer = await request(reader, writer, method, params, str(uuid.uuid4()))
        assert answer["ok"], answer
        return answer["result"]

    async def hook(**params):
        return await call("webhooks.outbound.save", enabled=False, **params)

    try:
        await core.start(shutdown)
        reader, writer, _ = await connect(socket)
        await hook(name="${ODIN_828_NAME}", url="https://example.invalid/${ODIN_828_PATH}")
        await hook(url="https://example.invalid/${ODIN_828_PATH}?token=${ODIN_828_QUERY}")
        row = await hook(name="signed in", url="https://user:${ODIN_828_PASS}@example.invalid/x")
        await hook(id=row["id"], name="${ODIN_828_NAME} two")
        await hook(id=row["id"], name="")
        assert "held-pass" not in str(await call("webhooks.outbound.list"))
        await hook(name="last", url="https://example.invalid/last")
        await call("mcp.save", name="stub", transport="http", enabled=False,
                   url="https://stub.invalid/${ODIN_828_PATH}/mcp?key=${ODIN_828_KEY}")
        # The page shows the addresses of this answer until it reads the list again.
        answer = await call("mcp.save", name="plain", transport="http", enabled=False,
                            url="https://stub.invalid/mcp?key=typed")
        assert {row["name"]: row["url_display"] for row in answer["servers"]} == {
            "stub": "https://stub.invalid/${ODIN_828_PATH}/mcp",
            "plain": "https://stub.invalid/mcp?key=••••"}
        assert {row["name"]: row["url_display"] for row in (await call("mcp.list"))["servers"]} == {
            "stub": "https://stub.invalid/held-path/mcp?key=••••",
            "plain": "https://stub.invalid/mcp?key=••••"}
        await call(COMPAT, changes=[{"path": "openai_compatible.base_url",
                                     "value": "https://${ODIN_828_HOST}.invalid/v1"}])
        await call("settings.set", changes=[{"path": "personality.custom_name",
                                             "value": "${ODIN_828_LABEL}"}])
        assert core.settings.config.personality.custom_name == "held-label"
        await call("models.agents.set", model="auto",
                   model_selection_hints={"gpt-6-luna": "${ODIN_828_HINT}"})
        await call("models.agents.set", model="")  # says the hints too
        assert core.settings.config.agents.model_selection_hints == {"gpt-6-luna": "held-hint"}
        kept, = core.store.connection.execute("SELECT count(*) FROM command_receipts").fetchone()
        assert kept == 12
        assert not [file.name for file in tmp_path.rglob("*")
                    if file.is_file() and b"held-" in file.read_bytes()]
        written = paths.config_file.read_text()
        assert all(f"${{ODIN_828_{name}}}" in written
                   for name in ("PATH", "QUERY", "NAME", "HOST", "LABEL", "HINT"))
    finally:
        if writer is not None:
            writer.close()
            await writer.wait_closed()
        await core.close()
        os.close(shutdown)
        os.close(keep_open)


async def test_an_answer_says_what_its_command_changed_in_the_settings(tmp_path):
    """By that the app tells its own change from one that was made elsewhere."""
    paths, socket, token = core_profile(tmp_path)
    core = core_service(paths, socket, token, Provider())
    core._secret_backend = MemoryKeyring()
    shutdown, keep_open = os.pipe()
    writer = None
    try:
        await core.start(shutdown)
        reader, writer, _ = await connect(socket)

        async def switch(enabled, command=None):
            before = core.settings.revision
            answer = await request(reader, writer, "tools.set_enabled",
                                   {"name": "parse_time", "enabled": enabled}, command)
            assert answer["ok"]
            return answer.get("settings_change"), before, core.settings.revision

        def edited_by_hand(setting):
            document = yaml.safe_load(paths.config_file.read_text()) | setting
            paths.config_file.write_text(yaml.safe_dump(document))

        command = str(uuid.uuid4())
        change, first, second = await switch(False, command)
        assert change == {"previous_rev": first, "rev": second} and first != second
        assert (await switch(False, command))[0] == change  # asked again: the same answer
        assert await switch(False) == (None, second, second)  # it was off already
        edited_by_hand({"live_updates": True})
        change, before, now = await switch(True)
        assert change == {"previous_rev": before, "rev": now} and before != second

        invoke = core.management.invoke

        async def while_the_file_is_edited(method, params):
            answer = await invoke(method, params)
            edited_by_hand({"live_updates": False})
            return answer

        core.management.invoke = while_the_file_is_edited
        change, before, now = await switch(True)
        assert change is None and before != now
    finally:
        if writer is not None:
            writer.close()
            await writer.wait_closed()
        await core.close()
        os.close(shutdown)
        os.close(keep_open)


async def test_a_webhook_without_a_name_shows_its_address_never_the_sign_in(service, monkeypatch):
    monkeypatch.setenv("ODIN_828_PATH", "north" * 30)  # longer than a name may be
    address = "https://example.invalid/${ODIN_828_PATH}"
    hooks = IntegrationsService(service)

    async def names():
        return [row["name"] for row in (
            await hooks.handle("webhooks.outbound.list", {}))["webhooks"]]

    row = await hooks.handle("webhooks.outbound.save", {"url": address})
    await hooks.handle("webhooks.outbound.save", sent_back(row, name=""))
    assert await names() == ["https://example.invalid/" + "north" * 30]
    row = await hooks.handle("webhooks.outbound.save", {
        "name": "one", "url": address.replace("//", "//user:private-fixture-pass@")})
    await hooks.handle("webhooks.outbound.save", sent_back(row, name=""))
    assert await names() == ["https://example.invalid/" + "north" * 30] * 2
    shown = (await hooks.handle("webhooks.outbound.list", {}))["webhooks"]
    await hooks.handle("webhooks.outbound.save", sent_back(shown[0], enabled=False))
    assert [(saved["name"], saved["url"]) for saved in targets(service)] == [("", address)] * 2
    assert "private-fixture-pass" not in text(service)
    assert len(await deliveries(service)) == 2


@pytest.mark.parametrize("private", ["?token=fixture", "#fixture", "?a=1#fixture"])
@pytest.mark.parametrize("how", ["created", "name cleared", "address replaced"])
async def test_a_webhook_without_a_name_does_not_show_what_follows_its_path(
    service, private, how
):
    """That can hold a token: the page keeps it to itself too."""
    address = "https://example.invalid/office"
    hooks = IntegrationsService(service)
    row = await hooks.handle("webhooks.outbound.save", {
        "name": "one" if how == "name cleared" else "",
        "url": address if how == "address replaced" else address + private})
    if how != "created":
        change = {"name": ""} if how == "name cleared" else {"url": address + private}
        row = await hooks.handle("webhooks.outbound.save", sent_back(row, **change))
    assert row["name"] == address
    for config in (service.config, restarted(service)):
        other = IntegrationsService(SettingsService(service.paths, service.secrets, config=config))
        shown, = (await other.handle("webhooks.outbound.list", {}))["webhooks"]
        assert (shown["name"], shown["url"]) == (address, address + private)
    assert targets(service)[0]["name"] == ""
    assert await deliveries(service) == [address + private]


@pytest.mark.parametrize("address, typed", [
    ("https://example.invalid/${ODIN_828_PATH}", "https://user:new@example.invalid/north"),
    ("${ODIN_828_BASE}/x", "https://user:new@example.invalid/north/x"),
    ("${ODIN_828_OTHER:-https://example.invalid/north}/x",
     "https://user:new@example.invalid/north/x"),
    # It had a sign-in with a variable beside it, and now without one.
    ("https://user:new@example.invalid/${ODIN_828_PATH}", "https://user:new@example.invalid/north"),
    # Another variable that reads the same today is still a change.
    ("https://example.invalid/${ODIN_828_PATH}",
     "https://user:new@example.invalid/${ODIN_828_OTHER:-north}"),
])
async def test_a_webhooks_new_sign_in_stays_with_the_address_it_was_typed_in(
    service, monkeypatch, address, typed
):
    """The file has one part and the keyring the whole: both as typed, or they would part."""
    monkeypatch.setenv("ODIN_828_PATH", "north")
    monkeypatch.setenv("ODIN_828_BASE", "https://example.invalid/north")
    monkeypatch.delenv("ODIN_828_OTHER", raising=False)
    hooks = IntegrationsService(service)
    row = await hooks.handle("webhooks.outbound.save", {"name": "one", "url": address})
    await hooks.handle("webhooks.outbound.save", sent_back(row, url=typed))
    assert await deliveries(service) == [persistence.resolve_submitted(typed)]
    monkeypatch.setenv("ODIN_828_PATH", "south")
    for value in ("https://example.invalid/south", "south"):
        monkeypatch.setenv("ODIN_828_BASE", value)
        monkeypatch.setenv("ODIN_828_OTHER", value)
        assert await deliveries(service) == [persistence.resolve_submitted(typed)]


async def test_a_stored_address_that_lost_its_sign_in_is_never_used(harness):  # noqa: F811
    service, *_ = harness
    settings = service.settings
    hooks = IntegrationsService(settings)
    row = await hooks.handle("webhooks.outbound.save", {
        "name": "one", "url": "https://user:new@example.invalid/x"})
    settings.secrets.set(_url_secret_name(row["id"]), "https://example.invalid/x")
    status = await hooks.handle("webhooks.outbound.list", {})
    assert not status["webhooks"]
    assert [skipped["id"] for skipped in status["skipped_webhooks"]] == [row["id"]]
    await save_mcp(service, transport="http", url="https://user:new@stub.invalid/mcp")
    settings.secrets.set(_secret_path("stub", "url"), "https://stub.invalid/mcp")
    with pytest.raises(ValueError, match="binding changed"):
        service._hydrate_server("stub", settings.config.mcp.servers["stub"])


async def test_a_webhooks_events_change_after_any_other_save(service):
    """An ordinary save lays the whole file out again, the events list too."""
    hooks = IntegrationsService(service)
    row = await hooks.handle("webhooks.outbound.save", {
        "name": "office", "url": "https://example.invalid/office", "events": ["alert"]})
    later = "\n# for later:\n# tools:\n#   tool_timeouts: {web_search: 55}\n"
    service.paths.config_file.write_text(text(service) + later)
    for zone, events in (("Europe/Oslo", ["alert", "health"]), ("Europe/Rome", []),
                         ("UTC", ["loop"])):
        await save(service, "settings.set", [{"path": "timezone", "value": zone}])
        row = await hooks.handle("webhooks.outbound.save", sent_back(row, events=events))
        assert row["events"] == targets(service)[0]["events"] == events
        assert restarted(service) == service.config
        assert "# preserved" in text(service) and later in text(service)


@pytest.mark.parametrize("layout", [
    "[${E}, 'loop']", "\n        - ${E}\n        - loop",
    "\n      - ${E}\n      - loop",  # as an ordinary save writes it
    "\n      - ${E}\n      - >-\n        loop",
])
@pytest.mark.parametrize("chosen, written", [
    (["health", "loop", "alert"], ["${E}", "loop", "alert"]), (["health"], ["${E}"]),
    (["loop"], ["loop"]), ([], []), (["${ODIN_828_ABSENT:-health}", "loop"], None),
])
async def test_the_events_that_stay_keep_their_references(
    tmp_path, monkeypatch, layout, chosen, written
):
    """The form sends the whole list, with what the references stand for."""
    monkeypatch.setenv("ODIN_828_EVENT", "health")
    reference = "${ODIN_828_EVENT}"
    written = [event.replace("${E}", reference) for event in written or chosen]
    head = ("# kept\noutbound_webhooks:\n  targets:\n    - name:   one   # as it is\n"
            "      url: https://example.invalid/one\n      events:")
    tail = "\n    # - url: https://example.invalid/later\n      enabled: true\n"
    if ">" not in layout:  # which would take a remark and a blank line for its own text
        tail = "  # why\n" + tail
    service = profile(tmp_path, f"{head} {layout}{tail}".replace("${E}", f"'{reference}'"))
    hooks = IntegrationsService(service)
    row, = (await hooks.handle("webhooks.outbound.list", {}))["webhooks"]
    assert row["events"] == ["health", "loop"]
    answer = await hooks.handle("webhooks.outbound.save", sent_back(row, events=chosen))
    assert answer["events"] == targets(service)[0]["events"] == written
    assert text(service).startswith(head) and tail in text(service)
    monkeypatch.setenv("ODIN_828_EVENT", "schedule")
    assert restarted(service).outbound_webhooks.targets[0].events == (
        persistence.resolve_submitted(written))


@pytest.mark.parametrize("dash", [" - ", "  - ", "   - ", "    - ", "  -\n    ", "{"])
@pytest.mark.parametrize("events", ["[alert]", "\n{}- alert"])
@pytest.mark.parametrize("line_end", ["\n", "\r\n"])
async def test_a_webhook_save_touches_nothing_else_in_the_file(tmp_path, dash, events, line_end):
    """What a person wrote around the webhooks stays: remarks, blank lines, spacing, line ends."""
    indent = " " * len(dash.splitlines()[-1])

    def row(name):
        if dash == "{":
            return f"    - {{name: {name}, url: 'https://example.invalid/{name}', events: [alert]}}"
        return (f"{dash}name: {name}   # {name}\n{indent}url: https://example.invalid/{name}\n"
                f"{indent}# inside {name}\n{indent}events: {events.format(indent)}")

    head = ("timezone:   UTC # zone\n\n# before\noutbound_webhooks:\n"
            f"{' ' if dash == ' - ' else '  '}targets:  # these\n")
    between = "\n\n    # between\n# - name: parked\n"
    tail = "\n\n    # after\n# later:\n#   more: 1\nbrowser: {enabled:   false}\n"
    before = (head + row("one") + between + row("two") + tail).replace("\n", line_end)
    service = profile(tmp_path, before)
    hooks = IntegrationsService(service)

    async def change(method, **params):
        await hooks.handle(f"webhooks.outbound.{method}", params)
        written = service.paths.config_file.read_bytes().decode()
        assert written.replace("\r\n", "").count("\n") == (
            0 if line_end == "\r\n" else written.count("\n"))
        assert restarted(service) == service.config
        return written.replace("\r\n", "\n")

    one, two = (await hooks.handle("webhooks.outbound.list", {}))["webhooks"]
    written = await change("save", **sent_back(two, events=["health", "loop"]))
    assert written.startswith(head + row("one") + between) and written.endswith(tail)
    assert targets(service)[1]["events"] == ["health", "loop"]
    written = await change("save", name="three", url="https://example.invalid/three")
    assert written.startswith(head + row("one") + between) and written.endswith(tail)
    assert [target["name"] for target in targets(service)] == ["one", "two", "three"]
    written = await change("delete", id=one["id"])
    assert written.startswith(head) and between in written and written.endswith(tail)
    assert [target["name"] for target in targets(service)] == ["two", "three"]


async def test_a_webhook_section_with_anchors_is_left_as_it_is(tmp_path):
    """Through an anchor, a change to one webhook would change the other."""
    before = ("outbound_webhooks:\n  targets:\n  - &one\n    name: one\n"
              "    url: https://example.invalid/one\n  - <<: *one\n    name: two\n")
    service = profile(tmp_path, before)
    hooks = IntegrationsService(service)
    _, row = (await hooks.handle("webhooks.outbound.list", {}))["webhooks"]
    for method, params in (("save", sent_back(row, enabled=False)), ("delete", {"id": row["id"]}),
                           ("save", {"url": "https://example.invalid/new"})):
        with pytest.raises(MethodError, match="not saved"):
            await hooks.handle(f"webhooks.outbound.{method}", params)
        assert text(service) == before and restarted(service) == service.config


async def test_an_edit_that_would_reach_another_webhook_is_refused(tmp_path, monkeypatch):
    """The text is read again before it is written, with every webhook in it."""
    before = ("outbound_webhooks:\n  targets:\n  - url: https://example.invalid/one\n"
              "  - url: https://example.invalid/two\n    name: two\n")
    service = profile(tmp_path, before)
    hooks = IntegrationsService(service)
    _, row = (await hooks.handle("webhooks.outbound.list", {}))["webhooks"]
    replace = WebhookTextPatch._replace_value

    def too_much(source, *args):
        replace(source, *args)
        source.text = source.text.replace("invalid/one", "invalid/other")

    monkeypatch.setattr(WebhookTextPatch, "_replace_value", too_much)
    with pytest.raises(MethodError, match="not saved"):
        await hooks.handle("webhooks.outbound.save", sent_back(row, name="new"))
    assert text(service) == before and restarted(service) == service.config


async def test_a_webhook_edit_the_app_cannot_adopt_gives_the_file_back(tmp_path, monkeypatch):
    before = ("# kept\noutbound_webhooks:\n  targets:\n  - url:   https://example.invalid/x"
              "  # kept too\n")
    service = profile(tmp_path, before)
    hooks = IntegrationsService(service)
    row, = (await hooks.handle("webhooks.outbound.list", {}))["webhooks"]
    monkeypatch.setattr(hooks, "_apply_targets", lambda *args: False)
    with pytest.raises(MethodError, match="could not save"):
        await hooks.handle("webhooks.outbound.save", sent_back(
            row, url="https://user:new@example.invalid/x", secret="fixture-signing-value"))
    assert text(service) == before and restarted(service) == service.config
    assert await deliveries(service) == ["https://example.invalid/x"]


async def test_a_linked_settings_file_stays_a_link(service, monkeypatch):
    """The settings may be in a folder of one's own: every save goes there, and back."""
    config = service.paths.config_file
    kept = config.with_name("own.yml")
    config.rename(kept)
    config.symlink_to(kept)
    hooks = IntegrationsService(service)
    row = await hooks.handle("webhooks.outbound.save", {
        "name": "office", "url": "https://example.invalid/office", "events": ["alert"]})
    await save(service, "settings.set", [{"path": "timezone", "value": "Europe/Oslo"}])
    row = await hooks.handle("webhooks.outbound.save", sent_back(row, events=["health"]))
    before = kept.read_text()
    assert yaml.safe_load(before)["outbound_webhooks"]["targets"][0]["events"] == ["health"]
    monkeypatch.setattr(hooks, "_apply_targets", lambda *args: False)
    with pytest.raises(MethodError, match="could not save"):
        await hooks.handle("webhooks.outbound.save", sent_back(row, name="new"))
    assert config.is_symlink() and kept.read_text() == before


@pytest.mark.parametrize("before", ["north", "${ODIN_828_PATH}"])
async def test_a_signing_key_is_found_after_the_address_moved(tmp_path, monkeypatch, before):
    """A row written by hand has no ID, only one made from its address."""
    monkeypatch.setenv("ODIN_828_PATH", "north")
    service = profile(tmp_path, ORIGINAL + yaml.safe_dump({"outbound_webhooks": {"targets": [
        {"name": "one", "url": f"https://example.invalid/{before}"}]}}))
    hooks = IntegrationsService(service)
    row, = (await hooks.handle("webhooks.outbound.list", {}))["webhooks"]
    await hooks.handle("webhooks.outbound.save", sent_back(row, secret="fixture-signing-value", **(
        {} if before.startswith("$") else {"url": "https://example.invalid/${ODIN_828_PATH}"})))
    monkeypatch.setenv("ODIN_828_PATH", "south")
    again = IntegrationsService(
        SettingsService(service.paths, service.secrets, config=restarted(service)))
    status = await again.handle("webhooks.outbound.list", {})
    assert [(saved["url"], saved["has_secret"]) for saved in status["webhooks"]] == [
        ("https://example.invalid/south", True)]
    assert "skipped_webhooks" not in status


@pytest.mark.parametrize("marker", [{"signing_key_stored": True}, {}])
@pytest.mark.parametrize("how", ["add", "edit", "delete"])
async def test_a_key_stored_under_the_first_address_is_still_found(
    tmp_path, monkeypatch, marker, how
):
    """Any webhook save is enough: the ID its key is stored under is in the file from then on."""
    monkeypatch.setenv("ODIN_828_PATH", "north")
    service = profile(tmp_path, yaml.safe_dump({"outbound_webhooks": {"targets": [
        {"name": "other", "url": "https://example.invalid/other"},
        {"name": "alerts", "url": "https://example.invalid/${ODIN_828_PATH}", **marker}]}}))
    ident = _runtime_id(service.config.outbound_webhooks.targets[1], 1)
    service.secrets.set(_secret_name(ident), "fixture-signing-value")
    hooks = IntegrationsService(service)
    other, _ = (await hooks.handle("webhooks.outbound.list", {}))["webhooks"]
    if how == "delete":
        await hooks.handle("webhooks.outbound.delete", {"id": other["id"]})
    else:
        await hooks.handle("webhooks.outbound.save", sent_back(other, enabled=False) if (
            how == "edit") else {"url": "https://example.invalid/new"})
    assert {row["name"]: row.get("id") for row in targets(service)}["alerts"] == ident
    monkeypatch.setenv("ODIN_828_PATH", "south")
    again = IntegrationsService(
        SettingsService(service.paths, service.secrets, config=restarted(service)))
    status = await again.handle("webhooks.outbound.list", {})
    assert [saved["url"] for saved in status["webhooks"] if saved["has_secret"]] == [
        "https://example.invalid/south"]
    assert "skipped_webhooks" not in status


@pytest.mark.parametrize("own, how, meanwhile", [
    ({"url": "https://example.invalid/${ODIN_828_NOW}"}, "edit", "south"),
    ({"url": "https://example.invalid/${ODIN_828_NOW}"}, "add", "south"),
    # An ID that is another webhook's for now, and one that is empty.
    *(({"id": "${ODIN_828_NOW}"}, how, "other") for how in ("edit", "add", "delete")),
    *(({"id": "${ODIN_828_NOW:-}"}, how, None) for how in ("edit", "add", "delete")),
])
@pytest.mark.parametrize("name, value", [
    (_secret_name, "fixture-signing-value"), (_url_secret_name, "https://user:key@")])
@pytest.mark.parametrize("marked, locked", [(True, False), (True, True), (False, True)])
async def test_a_webhook_whose_entry_is_not_found_waits_for_it(
    tmp_path, monkeypatch, own, how, meanwhile, name, value, marked, locked
):
    """Its variable has another value for now, or the keyring is locked: no save settles that."""
    monkeypatch.setenv("ODIN_828_NOW", "north")
    row = {"name": "alerts", "url": "https://example.invalid/one", **own}
    if marked:
        row["signing_key_stored" if name is _secret_name else "private_url_stored"] = True
    service = profile(tmp_path, yaml.safe_dump({"outbound_webhooks": {"targets": [
        {"id": "other", "name": "other", "url": "https://example.invalid/other",
         "signing_key_stored": False, "private_url_stored": False}, row]}}).replace(
             "${ODIN_828_NOW:-}", "'${ODIN_828_NOW:-}'"))
    target = service.config.outbound_webhooks.targets[1]
    service.secrets.set(name(_runtime_id(target, 1)), (
        value if name is _secret_name else target.url.replace("https://", value)))

    async def start(now, locked=False):
        if now is None:
            monkeypatch.delenv("ODIN_828_NOW")
        else:
            monkeypatch.setenv("ODIN_828_NOW", now)
        service.secrets._backend.locked = locked
        hooks = IntegrationsService(
            SettingsService(service.paths, service.secrets, config=restarted(service)))
        return hooks, await hooks.handle("webhooks.outbound.list", {})

    hooks, status = await start(meanwhile, locked)
    other = next(saved for saved in status["webhooks"] if saved["name"] == "other")
    if how == "delete":
        await hooks.handle("webhooks.outbound.delete", {"id": other["id"]})
    else:
        await hooks.handle("webhooks.outbound.save", sent_back(other, enabled=False) if (
            how == "edit") else {"url": "https://example.invalid/new"})
    assert row in targets(service)
    _, status = await start("north")
    assert "skipped_webhooks" not in status
    saved = next(saved for saved in status["webhooks"] if saved["name"] == "alerts")
    assert saved["has_secret"] if name is _secret_name else "REDACTED" in saved["url"]


def test_an_id_made_for_a_row_is_never_one_that_another_row_has():
    row = schema.OutboundWebhookTarget(url="https://example.invalid/x")
    own = _runtime_id(row, 0)
    ids = _runtime_ids([row, *[row.model_copy(update={"id": own})] * 2])
    assert ids[1] == own and len(set(ids)) == 3


@pytest.mark.parametrize("name", ["no", "0123", "1e3", "it's: \"two\" # words", "~"])
async def test_a_webhooks_name_is_read_back_as_the_text_it_is(service, name):
    hooks = IntegrationsService(service)
    row = await hooks.handle("webhooks.outbound.save", {
        "name": name, "url": "https://example.invalid/one"})
    assert restarted(service).outbound_webhooks.targets[0].name == name == row["name"]
    for changed in ("plain", name):
        await hooks.handle("webhooks.outbound.save", sent_back(row, name=changed))
        assert restarted(service).outbound_webhooks.targets[0].name == changed


@pytest.mark.parametrize("quote", ["", "'", '"'])
@pytest.mark.parametrize("name", ["${ODIN_828_NAME}", "${ODIN_828_NAME:-none} and more"])
async def test_a_reference_can_be_typed_into_a_webhook_on_one_line(
    tmp_path, monkeypatch, quote, name
):
    monkeypatch.setenv("ODIN_828_NAME", "Harbor")
    service = profile(tmp_path, "outbound_webhooks:\n  targets:\n    - {name: "
                      f"{quote}one{quote}, url: https://example.invalid/one}}  # kept\n")
    hooks = IntegrationsService(service)
    row, = (await hooks.handle("webhooks.outbound.list", {}))["webhooks"]
    await hooks.handle("webhooks.outbound.save", sent_back(row, name=name))
    assert targets(service)[0]["name"] == name and text(service).endswith("}  # kept\n")
    monkeypatch.setenv("ODIN_828_NAME", "0123")
    assert restarted(service).outbound_webhooks.targets[0].name == (
        persistence.resolve_submitted(name))


@pytest.mark.parametrize("now", ["Harbor", "O'Brien"])
@pytest.mark.parametrize("later", ["O'Brien", "Harbor and more"])
@pytest.mark.parametrize("other_save", [False, True])
async def test_an_apostrophe_behind_a_webhooks_name_does_not_stop_the_next_start(
    service, monkeypatch, now, later, other_save
):
    """An apostrophe in the binding is part of the name, not a closing YAML quote."""
    monkeypatch.setenv("ODIN_828_NAME", now)
    hooks = IntegrationsService(service)
    row = await hooks.handle("webhooks.outbound.save", {
        "name": "Office", "url": "https://example.invalid/office", "events": ["alert"]})
    if other_save:
        await save(service, "settings.set", [{"path": "timezone", "value": "Europe/Oslo"}])
    await hooks.handle("webhooks.outbound.save", sent_back(row, name="${ODIN_828_NAME}"))
    assert targets(service)[0]["name"] == "${ODIN_828_NAME}"
    assert [target.name for target in hooks.dispatcher.list_webhooks()] == [now]
    monkeypatch.setenv("ODIN_828_NAME", later)
    assert restarted(service).outbound_webhooks.targets[0].name == later


@pytest.mark.parametrize("expected", [{}, {"expected_revision": None}])
async def test_a_file_changed_under_a_webhook_edit_is_left_as_it_is(
    service, monkeypatch, expected
):
    """The edit goes by the webhook's place in the file, which is another one now."""
    hooks = IntegrationsService(service)
    row = await hooks.handle("webhooks.outbound.save", {"url": "https://example.invalid/one"})
    by_hand = yaml.safe_dump({"outbound_webhooks": {"targets": [
        {"name": "new", "url": "https://example.invalid/new"}, *targets(service)]}})
    read = hooks._saved_rows

    def then_changed():
        rows = read()
        service.paths.config_file.write_text(by_hand)
        return rows

    monkeypatch.setattr(hooks, "_saved_rows", then_changed)
    with pytest.raises(MethodError) as error:
        await hooks.handle("webhooks.outbound.save", {
            "id": row["id"], "enabled": False, **expected})
    assert error.value.code == "stale_binding" and text(service) == by_hand


async def test_a_webhook_whose_id_is_a_reference_changes_and_goes(tmp_path, monkeypatch):
    monkeypatch.setenv("ODIN_828_ID", "office")
    service = profile(tmp_path, yaml.safe_dump({"outbound_webhooks": {"targets": [
        {"id": "${ODIN_828_ID}", "name": "one", "url": "https://example.invalid/one"}]}}))
    hooks = IntegrationsService(service)
    row, = (await hooks.handle("webhooks.outbound.list", {}))["webhooks"]
    await hooks.handle("webhooks.outbound.save", sent_back(row, name="two"))
    assert [(saved["id"], saved["name"]) for saved in targets(service)] == [
        ("${ODIN_828_ID}", "two")]
    await hooks.handle("webhooks.outbound.delete", {"id": "office"})
    assert targets(service) == []


# A variable in each kind of place: alone, in a list, in a map and in a map of maps, as text, as a
# number and as a switch.
EVERYWHERE = """\
timezone: Q${ODIN_828_ZONE}Q
computer:
  open_app_allowlist:
    - Q${ODIN_828_APP}Q
openai_compatible:
  max_tokens: Q${ODIN_828_COUNT}Q
  model_profiles:
    kept:
      total_window_tokens: 100000
      max_output_tokens: Q${ODIN_828_COUNT}Q
tools:
  tool_timeouts:
    run_command: Q${ODIN_828_COUNT}Q
outbound_webhooks:
  targets:
    - name: Q${ODIN_828_ZONE}Q
      url: Qhttps://example.invalid/${ODIN_828_PATH}Q
      events:
        - Q${ODIN_828_EVENT}Q
      enabled: Q${ODIN_828_SWITCH}Q
      verify_ssl: Q${ODIN_828_SWITCH}Q
    - name: by hand
      url: https://example.invalid/hand
      scrub_secrets: Q${ODIN_828_SWITCH}Q
mcp:
  servers:
    stub:
      command: stub-program
      args:
        - Q${ODIN_828_PATH}Q
      enabled: Q${ODIN_828_SWITCH}Q
      timeout_seconds: Q${ODIN_828_COUNT}Q
    remote:
      transport: http
      url: Qhttps://stub.invalid/${ODIN_828_PATH}Q
      enabled: Q${ODIN_828_SWITCH}Q
      timeout_seconds: Q${ODIN_828_COUNT}Q
"""
NOW, LATER = (dict(zip(("ZONE", "APP", "COUNT", "PATH", "EVENT", "SWITCH"), held)) for held in (
    ("Europe/Oslo", "org.example.One.desktop", "1024", "north", "health", "true"),
    ("Europe/Rome", "org.example.Two.desktop", "2048", "south", "loop", "false")))


@pytest.mark.parametrize("quote", ["", '"'])
async def test_a_save_changes_what_its_page_changes_and_no_reference(tmp_path, monkeypatch, quote):
    """The pages send back what they show. Later, with other values in the variables, the file
    must still say what it said before, with those changes."""
    def hold(values):
        for name, value in values.items():
            monkeypatch.setenv(f"ODIN_828_{name}", value)

    def written_by_hand(folder):
        (tmp_path / folder).mkdir()
        return profile(tmp_path / folder, EVERYWHERE.replace("Q", quote))

    def meaning(config):
        said = config.model_dump(exclude={"outbound_webhooks"})
        return said | {"webhooks": [
            row.model_dump(exclude={"id", "created_at", "signing_key_stored", "private_url_stored"})
            for row in config.outbound_webhooks.targets]}

    def edited(config):
        config.browser.enabled = False
        config.computer.open_app_allowlist.append("org.example.New.desktop")
        config.openai_compatible.context_utilization = 77
        profiles = config.openai_compatible.model_profiles
        profiles["local"] = type(profiles["kept"]).model_validate(LOCAL)
        config.tools.tool_timeouts["web_search"] = 50
        config.outbound_webhooks.targets[0].scrub_secrets = False
        stub, remote = (config.mcp.servers[name] for name in ("stub", "remote"))
        stub.cwd, remote.url = "/srv/fixture", "https://stub.invalid/north"
        return meaning(config)

    hold(NOW)
    service = written_by_hand("saved")
    shown = service.config.model_copy(deep=True)
    compat, timeouts = shown.openai_compatible, shown.tools.tool_timeouts
    await save(service, "settings.set", [
        {"path": "timezone", "value": shown.timezone},
        {"path": "browser.enabled", "value": False},
        {"path": "computer.open_app_allowlist",
         "value": [*shown.computer.open_app_allowlist, "org.example.New.desktop"]}])
    answer = await save(service, COMPAT, [
        {"path": "openai_compatible.max_tokens", "value": compat.max_tokens},
        {"path": "openai_compatible.context_utilization", "value": 77},
        {"path": PROFILES, "value": {
            "kept": compat.model_profiles["kept"].model_dump(exclude_unset=True),
            "local": LOCAL}}])
    # The page goes on with this answer: a number has to stay one there.
    said = {field["path"]: field["desired"] for field in answer["fields"]}
    assert said["openai_compatible.max_tokens"] == 1024
    assert said[PROFILES]["kept"]["max_output_tokens"] == 1024
    await ModelSettingsService(service).handle("tools.timeouts.set", {
        "overrides": {**timeouts, "web_search": 50}})
    hooks = IntegrationsService(service)
    first, _ = (await hooks.handle("webhooks.outbound.list", {}))["webhooks"]
    await hooks.handle("webhooks.outbound.save", sent_back(first, scrub_secrets=False))
    row = await hooks.handle("webhooks.outbound.save", {"url": "https://example.invalid/new"})
    await hooks.handle("webhooks.outbound.delete", {"id": row["id"]})
    servers = MCPService(service, manager=MCPManager(connection_factory=StubConnection))
    servers._write_marker("remote", set())  # as after its first connection: nothing is stored
    try:
        await servers.handle("mcp.save", {"name": "stub", "transport": "stdio",
                                          "cwd": "/srv/fixture"})
        # An address with a private part is saved as typed: the keyring has it once, whole.
        await servers.handle("mcp.save", {"name": "remote", "transport": "http",
                                          "url": "https://stub.invalid/north?key=typed"})
    finally:
        await servers.close()
    for step, values in (("now", NOW), ("later", LATER)):
        hold(values)
        assert meaning(restarted(service)) == edited(written_by_hand(step).config)


async def test_a_save_leaves_what_was_changed_by_hand_in_other_rows(service):
    hooks = IntegrationsService(service)
    for name in ("one", "gone", "two"):
        await hooks.handle("webhooks.outbound.save", {
            "name": name, "url": f"https://example.invalid/{name}"})
    one, gone, two = targets(service)
    # While the app runs: one row is copied with its ID, another is deleted.
    copied = one | {"name": "copy", "url": "https://example.invalid/copy", "events": []}
    service.paths.config_file.write_text(yaml.safe_dump(
        {"outbound_webhooks": {"targets": [one, copied, two]}}))
    await hooks.handle("webhooks.outbound.delete", {"id": gone["id"]})
    await hooks.handle("webhooks.outbound.save", {"id": one["id"], "enabled": False})
    assert [(row["name"], row["enabled"]) for row in targets(service)] == [
        ("one", False), ("copy", True), ("two", True)]
    assert restarted(service).outbound_webhooks == service.config.outbound_webhooks
    assert await deliveries(service) == [
        f"https://example.invalid/{name}" for name in ("one", "copy", "two")]
    await hooks.handle("webhooks.outbound.delete", {"id": one["id"]})
    assert [row["name"] for row in targets(service)] == ["copy", "two"]
    assert restarted(service).outbound_webhooks == service.config.outbound_webhooks


@pytest.mark.parametrize("alerts, health, path", [
    ("${ODIN_828_PATH}", "receive", "receive"),
    ("${ODIN_828_PATH}", "${ODIN_828_PATH}", "receive"),
    ("receive", "${ODIN_828_PATH}", "elsewhere"),  # the same address only from a later start on
])
async def test_no_webhook_takes_over_the_id_or_the_data_of_another(
    tmp_path, monkeypatch, alerts, health, path
):
    """Written by hand they have no IDs, only ones made from their place and address."""
    monkeypatch.setenv("ODIN_828_PATH", path)
    service = profile(tmp_path, yaml.safe_dump({"outbound_webhooks": {"targets": [
        {"name": name, "url": f"https://example.invalid/{address}"}
        for name, address in (("first", "first"), ("alerts", alerts), ("health", health))]}}))

    async def rows(hooks):
        status = await hooks.handle("webhooks.outbound.list", {})
        assert "skipped_webhooks" not in status
        return {row["name"]: row for row in status["webhooks"]}

    async def started():
        hooks = IntegrationsService(
            SettingsService(service.paths, service.secrets, config=restarted(service)))
        return hooks, await rows(hooks)

    hooks = IntegrationsService(service)
    shown = await rows(hooks)
    await hooks.handle("webhooks.outbound.save", sent_back(
        shown["alerts"], secret="fixture-signing-value"))
    await hooks.handle("webhooks.outbound.delete", {"id": shown["first"]["id"]})
    for path in ("moved", "receive"):
        monkeypatch.setenv("ODIN_828_PATH", path)
        hooks, again = await started()
        assert {name: row["has_secret"] for name, row in again.items()} == {
            "alerts": True, "health": False}
        assert again["alerts"]["id"] == shown["alerts"]["id"] != again["health"]["id"]
    for name in ("alerts", "health"):
        await hooks.handle("webhooks.outbound.save", sent_back(again[name], enabled=False))
        hooks, again = await started()
        assert again[name]["enabled"] is False
    await hooks.handle("webhooks.outbound.delete", {"id": again["health"]["id"]})
    assert list(await rows(hooks)) == ["alerts"] and len(targets(service)) == 1


async def test_a_webhook_is_checked_with_what_its_references_stand_for(service, monkeypatch):
    monkeypatch.setenv("ODIN_828_LONG", "x" * 135)
    monkeypatch.setenv("ODIN_828_URL", "https://example.invalid/private-fixture-path")
    hooks = IntegrationsService(service)
    for params, reason in (
        ({"name": "${ODIN_828_LONG}", "url": "https://example.invalid/hook"}, "name exceeds"),
        ({"url": "https://example.invalid/${ODIN_828_ABSENT}"}, "variable that is not set"),
        ({"url": "${ODIN_828_LONG}"}, "http:// or https://"),
        ({"url": "${ODIN_828_URL}", "events": [
            "all", "${ODIN_828_ABSENT:-all}"]}, "must be used alone"),
    ):
        with pytest.raises(MethodError, match=reason) as error:
            await hooks.handle("webhooks.outbound.save", params)
        assert "xxxx" not in str(error.value) and text(service) == ORIGINAL
    # A whole address may come from a variable, and names the target until it has a name.
    row = await hooks.handle("webhooks.outbound.save", {"url": "${ODIN_828_URL}"})
    assert [(saved["name"], saved["url"]) for saved in targets(service)] == [
        ("", "${ODIN_828_URL}")]
    with pytest.raises(MethodError, match="Name must be"):
        await hooks.handle("webhooks.outbound.save", {"id": row["id"], "name": "${ODIN_828_LONG}"})
    assert len(await deliveries(service)) == 1


async def test_a_webhooks_sign_in_goes_to_the_keyring_with_its_references(service, monkeypatch):
    monkeypatch.setenv("ODIN_828_PASS", "private-fixture-pass")
    monkeypatch.setenv("ODIN_828_PATH", "north")
    monkeypatch.setenv("ODIN_828_URL", "https://user:private-fixture-pass@example.invalid/x")
    hooks = IntegrationsService(service)
    with pytest.raises(MethodError, match="Enter the address itself"):
        await hooks.handle("webhooks.outbound.save", {"url": "${ODIN_828_URL}"})
    assert text(service) == ORIGINAL
    await hooks.handle("webhooks.outbound.save", {
        "name": "one", "url": "https://user:${ODIN_828_PASS}@example.invalid/${ODIN_828_PATH}"})
    await hooks.handle("webhooks.outbound.save", {
        "name": "two", "url": "https://example.invalid/two"})
    assert [saved["url"] for saved in targets(service)] == [
        "https://example.invalid/${ODIN_828_PATH}", "https://example.invalid/two"]
    assert "private-fixture-pass" not in text(service)
    assert (await deliveries(service))[0] == (
        "https://user:private-fixture-pass@example.invalid/north")
    monkeypatch.setenv("ODIN_828_PASS", "rotated")  # both parts are read at each start
    monkeypatch.setenv("ODIN_828_PATH", "south")
    assert (await deliveries(service))[0] == "https://user:rotated@example.invalid/south"
    # "Remove the sign-in" sends the public part back, as it reads now.
    monkeypatch.setenv("ODIN_828_PATH", "north")
    row = (await hooks.handle("webhooks.outbound.list", {}))["webhooks"][0]
    await hooks.handle("webhooks.outbound.save", sent_back(
        row, url="https://example.invalid/north"))
    assert targets(service)[0]["url"] == "https://example.invalid/${ODIN_828_PATH}"
    assert (await deliveries(service))[0] == "https://example.invalid/north"


async def test_an_mcp_address_keeps_its_references_beside_its_private_part(  # noqa: F811
    harness, monkeypatch  # noqa: F811
):
    service, *_ = harness
    monkeypatch.setenv("ODIN_828_PATH", "private-fixture-path")
    monkeypatch.setenv("ODIN_828_TOKEN", "first")
    monkeypatch.setenv("ODIN_828_URL", "https://stub.invalid/mcp?key=private-fixture-key")
    file = service.settings.paths.config_file

    def address():
        row = restarted(service.settings).mcp.servers["stub"]
        return row.url, MCPService._hydrate_server(service, "stub", row)["url"]

    before = file.read_text()
    with pytest.raises(MethodError, match="Enter the address itself") as error:
        await save_mcp(service, transport="http", url="${ODIN_828_URL}")
    assert "private-fixture" not in str(error.value) and file.read_text() == before
    await save_mcp(service, transport="http",
                   url="https://stub.invalid/${ODIN_828_PATH}/mcp?key=${ODIN_828_TOKEN}")
    await save_mcp(service, timeout_seconds=45)  # leaves both parts alone
    written = file.read_text()
    assert "https://stub.invalid/${ODIN_828_PATH}/mcp" in written
    assert "private-fixture-path" not in written and "key=" not in written
    public, whole = address()
    assert public == "https://stub.invalid/private-fixture-path/mcp"
    assert whole == public + "?key=first"
    assert service.manager.desired_servers()["stub"]["url"] == whole
    monkeypatch.setenv("ODIN_828_TOKEN", "rotated")
    monkeypatch.setenv("ODIN_828_PATH", "moved")
    assert address() == ("https://stub.invalid/moved/mcp",
                         "https://stub.invalid/moved/mcp?key=rotated")


@pytest.mark.parametrize("address, typed", [
    ("https://stub.invalid/${ODIN_828_PATH}/mcp", "https://stub.invalid/north/mcp?key=new"),
    ("${ODIN_828_BASE}/mcp", "https://user:new@stub.invalid/north/mcp"),
    ("${ODIN_828_OTHER:-https://stub.invalid/north}/mcp", "https://user:new@stub.invalid/north/mcp"),
    # It had a key with a variable beside it, and now without one.
    ("https://stub.invalid/${ODIN_828_PATH}/mcp?key=new", "https://stub.invalid/north/mcp?key=new"),
    ("https://stub.invalid/${ODIN_828_PATH}/mcp",
     "https://stub.invalid/${ODIN_828_OTHER:-north}/mcp?key=new"),
])
async def test_an_mcp_servers_new_key_stays_with_the_address_it_was_typed_in(  # noqa: F811
    harness, monkeypatch, address, typed  # noqa: F811
):
    service, *_ = harness
    for name in ("ABSENT", "OTHER"):
        monkeypatch.delenv(f"ODIN_828_{name}", raising=False)
    monkeypatch.setenv("ODIN_828_PATH", "north")
    monkeypatch.setenv("ODIN_828_BASE", "https://stub.invalid/north")

    def whole():
        row = restarted(service.settings).mcp.servers["stub"]
        return MCPService._hydrate_server(service, "stub", row)["url"]

    await save_mcp(service, transport="http", url=address,
                   tool_allowlist=["${ODIN_828_ABSENT:-look_up}"])
    await save_mcp(service, url=typed)
    now = persistence.resolve_submitted(typed)
    assert whole() == now == service.manager.desired_servers()["stub"]["url"]
    monkeypatch.setenv("ODIN_828_PATH", "south")
    for value in ("https://stub.invalid/south", "south"):
        monkeypatch.setenv("ODIN_828_BASE", value)
        monkeypatch.setenv("ODIN_828_OTHER", value)
        assert whole() == persistence.resolve_submitted(typed)
    written = service.settings.paths.config_file.read_text()
    assert "${ODIN_828_ABSENT:-look_up}" in written and "new" not in written


async def test_an_mcp_server_starts_with_what_its_references_say(harness, monkeypatch):  # noqa: F811
    service, *_ = harness
    monkeypatch.delenv("ODIN_828_ABSENT", raising=False)
    monkeypatch.setenv("ODIN_828_FOLDER", "/srv/fixture")
    await save_mcp(service, args=["--root", "${ODIN_828_FOLDER}"])
    assert service.settings.config.mcp.servers["stub"].args == ["--root", "/srv/fixture"]
    await save_mcp(service, timeout_seconds=45)
    written = service.settings.paths.config_file.read_text()
    assert "${ODIN_828_FOLDER}" in written and "/srv/fixture" not in written
    assert restarted(service.settings).mcp.servers["stub"].args == ["--root", "/srv/fixture"]
    with pytest.raises(MethodError, match="names an environment variable that is not set"):
        await save_mcp(service, args=["${ODIN_828_ABSENT}"])
    assert service.settings.paths.config_file.read_text() == written


# The writer itself, on a Desktop profile's file.


def write(service, *changes, **options):
    persistence.patch_config_paths(list(changes), path=service.paths.config_file, **options)


@pytest.mark.parametrize("value", ["off", "", "no", "1:30"])
def test_a_new_reference_reads_back_as_text(service, value):
    placeholder = "${ODIN_828_ABSENT:-" + value + "}"
    write(service, (("personality", "custom_name"), placeholder))
    assert placeholder in text(service)
    assert restarted(service).personality.custom_name == value


@pytest.mark.parametrize("value", [None, r"prefix\nword", "two\n  lines"])
def test_required_reference_is_checked_without_parsing_its_contents(service, monkeypatch, value):
    if value is not None:
        monkeypatch.setenv("ODIN_828_ABSENT", value)
    original = 'personality:\n  custom_name: "before"\n'
    service.paths.config_file.write_text(original)
    if value is None:
        with pytest.raises(persistence.ConfigPersistError):
            write(service, (("personality", "custom_name"), "${ODIN_828_ABSENT}"))
        assert text(service) == original
    else:
        write(service, (("personality", "custom_name"), "${ODIN_828_ABSENT}"))
        assert text(service) == original.replace("before", "${ODIN_828_ABSENT}")
        assert restarted(service).personality.custom_name == value


def test_a_file_that_would_not_start_is_never_written(service, monkeypatch):
    monkeypatch.setenv("ODIN_828_TOKEN", "private-fixture-value")
    original = 'personality: {custom_name: "${ODIN_828_TOKEN}"}\n# ${ODIN_828_ABSENT}\n'
    service.paths.config_file.write_text(original)
    with pytest.raises(persistence.ConfigPersistError) as error:
        write(service, (
            ("openai_compatible", "model_profiles", "broken", "max_output_tokens"), 100))
    assert "private-fixture-value" not in str(error.value)
    assert text(service) == original


def test_a_file_broken_by_hand_can_still_be_saved_to(service):
    # It could not start before this save either, so the save is not what stops the app; the
    # part that is wrong stays as written, and the save that repairs it is checked again.
    service.paths.config_file.write_text(
        "outbound_webhooks:\n  targets:\n    - scalar\nlogging:\n  level: INFO\n")
    write(service, (("logging", "level"), "DEBUG"))
    assert "- scalar" in text(service) and "level: DEBUG" in text(service)
    write(service, (("outbound_webhooks", "targets"), []))
    assert restarted(service).logging.level == "DEBUG"
    before = text(service)
    with pytest.raises(persistence.ConfigPersistError, match="startup configuration validation"):
        write(service, (("logging", "level"), ["not", "a", "level"]))
    assert text(service) == before


def test_an_unset_reference_already_in_the_file_does_not_stop_other_edits(service):
    original = 'timezone: "${ODIN_828_ABSENT}"\n'
    service.paths.config_file.write_text(original)
    with pytest.raises(persistence.ConfigPersistError, match="unset environment variable"):
        write(service, (("logging", "level"), "DEBUG"), (("timezone",), "${ODIN_828_ABSENT}"))
    assert text(service) == original
    # Nor does it hide a number the next start would read as octal.
    service.paths.config_file.write_text(
        original + "outbound_webhooks:\n  rate_limit_seconds: 010\n")
    write(service, (("timezone",), "Europe/Oslo"),
          (("outbound_webhooks", "rate_limit_seconds"), 10.0))
    assert restarted(service).timezone == "Europe/Oslo"
    assert restarted(service).outbound_webhooks.rate_limit_seconds == 10.0


def test_a_deleted_description_cannot_return_from_a_retired_model(service):
    successor = schema.RETIRED_MODEL_SUCCESSOR
    original = ("agents:\n  model_selection_hints:\n"
                f"    gpt-5.5: legacy hint\n    {successor}: current hint\n")
    service.paths.config_file.write_text(original)
    with pytest.raises(persistence.ConfigPersistError, match="would return at the next start"):
        write(service, (("agents", "model_selection_hints", successor),
                        persistence.DELETE_CONFIG_PATH))
    assert text(service) == original


def test_a_webhook_name_must_read_back_as_the_text_that_was_saved(service):
    original = (
        "outbound_webhooks:\n  targets:\n    - id: office\n"
        "      url: https://example.invalid/hook\n      name: off\n"
    )
    service.paths.config_file.write_text(original)
    with pytest.raises(persistence.ConfigPersistError, match="targets.0.name"):
        persistence.patch_webhook_targets(
            [{"id": "office", "name": "off"}], changed_fields={"office": {"name"}},
            path=service.paths.config_file)
    assert text(service) == original


def test_a_budget_edit_updates_the_spelling_already_in_the_file(service):
    original = (
        "openai_codex:\n  context_budget_overrides:\n"
        "    gpt-5.5: 270001 # legacy\n    codex-auto-review: 500000\n"
    )
    service.paths.config_file.write_text(original)
    write(service, (("openai_codex", "context_budget_overrides", "gpt-5.6-luna"), 600_000))
    assert text(service) == original.replace("500000", "600000")


def test_a_pending_credential_is_checked_without_touching_the_environment(service, monkeypatch):
    monkeypatch.setenv("ODIN_828_TOKEN", "O'Brien")
    service.paths.config_file.write_text("personality:\n  custom_name: 'prior'\n")
    write(service, (("personality", "custom_name"), "${ODIN_828_TOKEN}"),
          staged_env={"ODIN_828_TOKEN": "pending"})
    assert "${ODIN_828_TOKEN}" in text(service) and "pending" not in text(service)
    monkeypatch.setenv("ODIN_828_TOKEN", "pending")
    assert restarted(service).personality.custom_name == "pending"
