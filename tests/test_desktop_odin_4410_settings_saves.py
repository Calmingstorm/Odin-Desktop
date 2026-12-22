"""Odin 4.37.0-4.41.0's settings saves (#811, #828) through the methods the app calls.

Odin's suites (tests/test_config_save_startup.py, tests/test_compatible_endpoint_save.py) drive
his web API. These drive Desktop's settings, agents, webhook and MCP owners over the same writer:
what a save puts in force must be what the next start reads.
"""

from __future__ import annotations

import pytest
import yaml

from src.config import persistence, schema
from src.desktop.integrations import IntegrationsService
from src.desktop.management import MethodError
from src.desktop.model_settings import ModelSettingsService
from src.desktop.paths import ProfilePaths
from src.desktop.secrets import ProfileSecretStore
from src.desktop.settings import SettingsService, saved_settings
from src.llm import system_prompt
from src.llm.compatible_presets import HOSTED_PROVIDER_PRESETS
from src.reasoning import compatible_reasoning_dialect
from tests.test_desktop_mcp import harness  # noqa: F401 - shared fixture
from tests.test_desktop_mcp import save as save_mcp
from tests.test_desktop_settings import MemoryKeyring, save

ORIGINAL = "# preserved\npersonality:\n  custom_name: Odin\n"
COMPAT = "providers.compat.set"


def profile(tmp_path, text=ORIGINAL):
    paths = ProfilePaths.from_xdg(home=tmp_path, environ={})
    paths.create_private()
    paths.config_file.write_text(text)
    service = SettingsService(paths, ProfileSecretStore(paths, backend=MemoryKeyring()))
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
    """The settings the next start reads from this profile."""
    return SettingsService(service.paths, service.secrets).config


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


@pytest.mark.parametrize("name, change, output", [
    ("deepseek-v4-flash", {"path": ".deepseek-v4-flash.max_output_tokens", "value": 2000}, 2000),
    ("deepseek-v4-flash", {"path": ".deepseek-v4-flash", "delete": True}, None),
    ("local", {"path": ".local", "value": {
        "total_window_tokens": 8000, "max_output_tokens": 2000}}, 2000),
    ("local", {"path": "", "value": {"local": {
        "total_window_tokens": 8000, "max_output_tokens": 2000}}}, 2000),
])
async def test_a_model_profile_edit_keeps_the_shipped_ones(service, name, change, output):
    """A shipped profile that is removed goes back to what ships, at once as at a restart."""
    shipped = service.config.openai_compatible.model_profiles
    await save(service, COMPAT, [
        {**change, "path": "openai_compatible.model_profiles" + change["path"]}])
    live = service.config.openai_compatible.model_profiles
    assert set(live) == {"deepseek-v4-flash", "deepseek-v4-pro", name}
    assert live["deepseek-v4-pro"] == shipped["deepseek-v4-pro"]
    assert live[name].max_output_tokens == (output or shipped[name].max_output_tokens)
    assert restarted(service).openai_compatible.model_profiles == live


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
    before = text(service)
    # What the file would read back differently is refused, without showing it.
    with pytest.raises(MethodError) as error:
        await hooks.handle("webhooks.outbound.save", {"id": row["id"], "name": "${ODIN_828_NAME}"})
    assert "two" not in str(error.value) and text(service) == before
    await hooks.handle("webhooks.outbound.save", {
        "id": row["id"], "name": "${ODIN_828_ABSENT:-off}"})
    assert service.config.outbound_webhooks.targets[0].name == "off"
    assert restarted(service).outbound_webhooks == service.config.outbound_webhooks
    await hooks.handle("webhooks.outbound.delete", {"id": row["id"]})
    assert not service.config.outbound_webhooks.targets
    assert not restarted(service).outbound_webhooks.targets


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
def test_an_unset_or_lossy_reference_is_never_written(service, monkeypatch, value):
    if value is not None:
        monkeypatch.setenv("ODIN_828_ABSENT", value)
    original = 'personality:\n  custom_name: "before"\n'
    service.paths.config_file.write_text(original)
    with pytest.raises(persistence.ConfigPersistError):
        write(service, (("personality", "custom_name"), "${ODIN_828_ABSENT}"))
    assert text(service) == original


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
