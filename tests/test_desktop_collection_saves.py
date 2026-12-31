"""Edits in one page must not consume the next page's YAML or its notes."""

import pytest

from src.desktop.hosts import HostsService
from src.desktop.model_settings import ModelSettingsService
from src.desktop.settings import SettingsService
from tests.test_desktop_mcp import harness, save  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("entries", [
    " [${OLD_TOOL}, run_command]", "\n    - ${OLD_TOOL}\n    - run_command",
])
async def test_bound_tool_after_restart(harness, monkeypatch, entries):  # noqa: F811
    mcp, *_ = harness
    path = mcp.settings.paths.config_file
    monkeypatch.setenv("OLD_TOOL", '"parse_time"')
    path.write_text(f"tools:\n  disabled_tools:{entries}\n")
    settings = SettingsService(mcp.settings.paths, mcp.settings.secrets)
    assert settings.config.tools.disabled_tools == ["parse_time", "run_command"]
    await ModelSettingsService(settings).handle("tools.set_enabled", {
        "name": "read_file", "enabled": False})
    loaded = SettingsService(settings.paths, settings.secrets).config
    assert loaded.tools.disabled_tools == ["parse_time", "run_command", "read_file"]
    monkeypatch.setenv("OLD_TOOL", "  fetch_url  ")
    loaded = SettingsService(settings.paths, settings.secrets).config
    assert loaded.tools.disabled_tools == ["fetch_url", "run_command", "read_file"]


@pytest.mark.parametrize("entries", [" [${ARG}, old]", "\n        - ${ARG}\n        - old"])
async def test_bound_mcp_argument_after_restart(harness, monkeypatch, entries):  # noqa: F811
    mcp, *_ = harness
    monkeypatch.setenv("ARG", '"private-arg"')
    await save(mcp, args=["private-arg", "old"])
    path = mcp.settings.paths.config_file
    path.write_text("mcp:\n  servers:\n    stub:\n      command: stub-program\n"
                    f"      args:{entries}\n")
    await save(mcp, args=["private-arg", "new"])
    assert "private-arg" not in path.read_text()
    loaded = SettingsService(mcp.settings.paths, mcp.settings.secrets).config
    assert loaded.mcp.servers["stub"].args == ["private-arg", "new"]


@pytest.mark.parametrize("edit", ["change", "prepend", "reorder", "remove"])
async def test_equal_mcp_arguments_keep_their_flags_after_restart(
    harness, monkeypatch, edit,  # noqa: F811
):
    mcp, *_ = harness
    monkeypatch.setenv("FROM", "here")
    monkeypatch.setenv("DEST", "here")
    await save(mcp, args=["--from", "${FROM}", "--to", "${DEST}"])
    args = {
        "change": ["--from", "changed", "--to", "here"],
        "prepend": ["--verbose", "--from", "changed", "--to", "here"],
        "reorder": ["--to", "here", "--from", "here"],
        "remove": ["--to", "here"],
    }[edit]
    await save(mcp, args=args)
    monkeypatch.setenv("FROM", "source")
    monkeypatch.setenv("DEST", "destination")
    loaded = SettingsService(mcp.settings.paths, mcp.settings.secrets).config
    wanted = list(args)
    wanted[wanted.index("--to") + 1] = "destination"
    if edit == "reorder":
        wanted[wanted.index("--from") + 1] = "source"
    assert loaded.mcp.servers["stub"].args == wanted


async def test_attachment_folder_after_restart(harness, monkeypatch):  # noqa: F811
    mcp, *_ = harness
    path = mcp.settings.paths.config_file
    monkeypatch.setenv("FOLDER", '"/example/first"')
    path.write_text("email:\n  allowed_attachment_dirs: [${FOLDER}, /example/old]\n")
    settings = SettingsService(mcp.settings.paths, mcp.settings.secrets)
    wanted = ["/example/first", "/example/new"]
    await settings.handle("settings.set", {"expected_revision": settings.revision,
                          "changes": [{"path": "email.allowed_attachment_dirs", "value": wanted}]})
    assert "/example/first" not in path.read_text()
    loaded = SettingsService(settings.paths, settings.secrets).config
    assert loaded.email.allowed_attachment_dirs == wanted


async def test_setting_and_tool_edits_keep_notes_and_typed_bindings(harness, monkeypatch):  # noqa: F811
    mcp, *_ = harness
    path = mcp.settings.paths.config_file
    monkeypatch.setenv("LIMIT", "33")
    path.write_text("tools:\n  disabled_tools: [run_command, # keep, here\n    parse_time]\n"
                    "  tool_timeouts:\n    run_command: ${LIMIT} # fast\n    # parked\n"
                    "    parse_time: 15\n  # after\n")
    settings = SettingsService(mcp.settings.paths, mcp.settings.secrets)
    await settings.handle("settings.set", {"expected_revision": settings.revision,
                          "changes": [{"path": "timezone", "value": "Europe/Oslo"}]})
    tools = ModelSettingsService(settings)
    await tools.handle("tools.set_enabled", {"name": "read_file", "enabled": False})
    await tools.handle("tools.timeouts.set", {"overrides": {"run_command": 33, "read_file": 10}})
    for note in ("# keep, here", "${LIMIT} # fast", "# parked", "# after"):
        assert path.read_text().count(note) == 1
    monkeypatch.setenv("LIMIT", "51")
    loaded = SettingsService(settings.paths, settings.secrets).config.tools
    assert loaded.disabled_tools == ["run_command", "parse_time", "read_file"]
    assert loaded.tool_timeouts == {"run_command": 51, "read_file": 10}


async def test_edit_then_remove_host_and_server_keeps_sibling_notes(harness, monkeypatch):  # noqa: F811
    mcp, *_ = harness
    monkeypatch.setenv("ARG", "alpha")
    await save(mcp, args=["${ARG}", "beta"])
    path = mcp.settings.paths.config_file
    path.write_text("tools:\n  hosts:\n    lab:\n      address: 127.0.0.1\n"
                    "    # next host\n    other: {address: 127.0.0.1}\n"
                    "mcp:\n  enabled: true\n  servers:\n    stub:\n      command: stub-program\n"
                    "      args:\n        - ${ARG} # argument\n        - beta\n"
                    "    # next server\n    spare: {command: spare}\n")
    await save(mcp, args=["alpha", "gamma"])
    assert "${ARG} # argument" in path.read_text()
    await mcp.handle("mcp.delete", {"name": "stub"})
    settings = SettingsService(mcp.settings.paths, mcp.settings.secrets)
    hosts = HostsService(settings)
    await hosts.handle("hosts.set_enabled", {"alias": "lab", "enabled": False})
    await hosts.handle("hosts.delete", {"alias": "lab"})
    text = path.read_text()
    assert "# next server\n    spare:" in text and "# next host\n    other:" in text
    loaded = SettingsService(settings.paths, settings.secrets).config
    assert set(loaded.tools.hosts) == {"other"}
    assert set(loaded.mcp.servers) == {"spare"}


@pytest.mark.parametrize("value", ["*defaults", "!!seq\n    - run_command"])
async def test_detach_one_tool_list_without_copying_the_anchors_notes(harness, value):  # noqa: F811
    mcp, *_ = harness
    path = mcp.settings.paths.config_file
    path.write_text("defaults: &defaults [run_command] # shared\n# profile\n"
                    f"tools:\n  disabled_tools: {value} # here\n  # after\n"
                    "mcp: {servers: {spare: {command: spare, args: *defaults}}}\n")
    settings = SettingsService(mcp.settings.paths, mcp.settings.secrets)
    await ModelSettingsService(settings).handle("tools.set_enabled", {
        "name": "read_file", "enabled": False})
    loaded = SettingsService(settings.paths, settings.secrets).config
    assert loaded.tools.disabled_tools == ["run_command", "read_file"]
    assert loaded.mcp.servers["spare"].args == ["run_command"]


@pytest.mark.parametrize("names", ["run_command", "run_command, read_file", '"run_command"',
                                    "run_command,", "", "run_command, run_command"])
async def test_tool_toggle_keeps_bare_flow_splice(harness, monkeypatch, names):  # noqa: F811
    mcp, *_ = harness
    path = mcp.settings.paths.config_file
    monkeypatch.setenv("DISABLED", names)
    path.write_text("tools: {disabled_tools: [${DISABLED}]}\n")
    settings = SettingsService(mcp.settings.paths, mcp.settings.secrets)
    await ModelSettingsService(settings).handle("tools.set_enabled", {
        "name": "parse_time", "enabled": False})
    assert "[${DISABLED}, parse_time]" in path.read_text()
    for later in ("fetch_url, web_search", "fetch_url, web_search,", ""):
        monkeypatch.setenv("DISABLED", later)
        loaded = SettingsService(settings.paths, settings.secrets).config
        assert loaded.tools.disabled_tools == (
            ["fetch_url", "web_search", "parse_time"] if later else ["parse_time"])


@pytest.mark.parametrize("binding", ["run_command # legacy", "!!str run_command", "*tool"])
async def test_legacy_tool_restriction_still_applies(harness, monkeypatch, binding):  # noqa: F811
    mcp, *_ = harness
    monkeypatch.setenv("D", binding)
    mcp.settings.paths.config_file.write_text(
        "old: &tool run_command\ntools:\n  disabled_tools:\n    - ${D}\n")
    settings = SettingsService(mcp.settings.paths, mcp.settings.secrets)
    assert settings.config.tools.disabled_tools == ["run_command"]


@pytest.mark.parametrize("first", [True, False])
async def test_removed_timeout_never_returns_through_merge(harness, first):  # noqa: F811
    mcp, *_ = harness
    path = mcp.settings.paths.config_file
    entries = ["    <<: *limits\n", "    read_file: 21\n"]
    path.write_text("defaults: &limits {read_file: 21, run_command: 33}\n"
                    "tools:\n  tool_timeouts:\n" + "".join(entries if first else reversed(entries)))
    settings = SettingsService(mcp.settings.paths, mcp.settings.secrets)
    await ModelSettingsService(settings).handle("tools.timeouts.set", {
        "overrides": {"read_file": 21}})
    loaded = SettingsService(settings.paths, settings.secrets).config
    assert loaded.tools.tool_timeouts == {"read_file": 21}


async def test_changing_splice_to_literal_invalidates_revision(harness, monkeypatch):  # noqa: F811
    mcp, *_ = harness
    path = mcp.settings.paths.config_file
    monkeypatch.setenv("DISABLED", "run_command, read_file")
    path.write_text('tools: {disabled_tools: ["${DISABLED}"]}\n')
    settings = SettingsService(mcp.settings.paths, mcp.settings.secrets)
    revision = settings.revision
    path.write_text('tools: {disabled_tools: [${DISABLED}]}\n')
    assert settings.revision != revision
