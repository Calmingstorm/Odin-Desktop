"""Odin 4.37.0 to 4.41.0 on Windows: the carried fixes in the bodies Windows replaces.

- The connection test, a raw read and a patch find their own output after what ssh prints
  first, such as a login banner (#916). The connection test's cases are the Linux ones.
- A Node script keeps an extension Node runs modules by (#900).
- A command that never ran, or whose connection failed, says so, so that validate_action does
  not take its text for the command's own output.
- A settings save is checked with the values its ``${VAR}`` references will have (#811).
- A webhook save goes through Odin's row writer, over Windows' own lock and write.
"""
from __future__ import annotations

import base64
import os
import shutil
import tempfile
from types import SimpleNamespace

import pytest

from src.config import persistence
from src.config.schema import load_config
from src.desktop.platform import windows_exec as wx
from src.desktop.platform import windows_tools as tools
from src.tools.command_shell import CommandUnavailable
from tests.test_desktop_host_enrollment_lifecycle import (  # noqa: F401 (the Linux cases)
    test_a_banner_is_never_a_changed_host_key,
    test_a_changed_host_key_is_recognized_and_explained,
    test_platform_is_the_probes_own_line,
)
from tests.windows.test_windows_scripts import run, tool
from tests.windows.test_windows_ssh import FakeProcess, spawning, ssh
from tests.windows.test_windows_tools import PATCH, Full, meta, patcher, reader, transported
from tests.windows.test_windows_validate import closed_port, validate

BANNER = "Authorized use only.\n"


async def test_a_raw_read_starts_after_what_ssh_printed(monkeypatch):
    content = base64.b64encode(b"first\nsecond\n").decode() + "\n" + meta(1, 200, 1, 2, "-", 13)
    inp = {"path": "/srv/x.txt", "host": "h", "raw": True}
    transported(monkeypatch, content)
    plain = await tools.handle_read_file(reader(), inp)
    assert plain[1] == 0 and "first\nsecond\n" in plain[0]
    transported(monkeypatch, BANNER + content)
    assert await tools.handle_read_file(reader(), inp) == plain
    transported(monkeypatch, BANNER + "ERROR\t12\n")
    assert await tools.handle_read_file(reader(), inp) == (
        "Error: source line 12 exceeds the read_file output budget; no lines returned.", 1)


async def test_a_patch_result_is_read_after_what_ssh_printed(monkeypatch):
    fake = patcher(monkeypatch, (BANNER + '{"ok":true,"changed":["x.txt"]}', 0))
    assert await tools.handle_apply_patch(fake, {
        "host": "h", "root": "C:\\p", "patch_text": PATCH}) == (
        "Applied patch successfully:\n- x.txt", 0)


@pytest.mark.parametrize("filename, extension", [
    ("job.mjs", ".mjs"), ("job.cjs", ".cjs"), ("job.js", ".js"), ("report.txt", ".js"),
    (None, ".js")])
def test_a_node_script_keeps_an_extension_node_knows(tmp_path, monkeypatch, filename, extension):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    owner = wx.ScriptFile()
    wx.write_script("console.log(1)", filename, "node", owner)
    try:
        assert os.path.splitext(owner.path)[1] == extension
        assert os.path.basename(owner.path).startswith(filename.split(".")[0] if filename else "")
    finally:
        owner.remove()


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")
@pytest.mark.parametrize("filename, script", [
    ("job.mjs", "import fs from 'node:fs'; console.log('ran', typeof fs.readFileSync)"),
    ("job.mjs", "console.log('ran', await Promise.resolve(5))"),
    ("job.cjs", "console.log('ran', typeof require('fs').readFileSync)"),
])
async def test_node_runs_modules_and_commonjs(tmp_path, filename, script):
    code, text = await run(tool(tmp_path), script, interpreter="node", filename=filename)
    assert code == 0 and text.startswith("ran"), text


async def test_a_command_that_never_ran_says_so(tmp_path, monkeypatch):
    # At the limit of commands at once, here and over SSH.
    for address, name in (("127.0.0.1", "subprocess"), ("192.0.2.7", "ssh")):
        fake = SimpleNamespace(
            bulkheads={name: Full()}, config=SimpleNamespace(
                command_timeout_seconds=5, ssh_retry=SimpleNamespace(
                    max_retries=1, base_delay=0, max_delay=0),
                ssh_key_path="k", ssh_known_hosts_path="kh"),
            _command_shell_mode=lambda: "auto", _ensure_local_workspace=lambda: str(tmp_path))
        code, output = await tools.exec_command(fake, address, "echo hi")
        assert code == 1 and "bulkhead full" in output
        assert isinstance(output, CommandUnavailable)

    async def broken(*_args, **_kwargs):
        raise OSError("no process today")

    monkeypatch.setattr(wx, "spawn", broken)
    code, output = await wx.run_local_command("Write-Output hi", timeout=5)
    assert code == 1 and output.startswith("Local exec error: ")
    assert isinstance(output, CommandUnavailable)


async def test_only_a_commands_own_exit_is_its_answer(monkeypatch):
    # The command tools and validate_action's checks: 255 is ssh's own failure too.
    closed = b"kex_exchange_identification: Connection closed\n"
    for process, code in ((FakeProcess(255, lines=[closed]), 255),
                          (OSError("no such program"), 1),
                          (FakeProcess(hang=True), 1)):
        spawning(monkeypatch, process)
        result = await ssh(max_retries=1, timeout=0.2, end_with_channel=True)
        assert result[0] == code and isinstance(result[1], CommandUnavailable)
    spawning(monkeypatch, FakeProcess(3, lines=[b"not today\n"]))
    code, output = await ssh(max_retries=1, end_with_channel=True)
    assert (code, output) == (3, "not today\n") and not isinstance(output, CommandUnavailable)


async def test_a_probe_answers_within_its_own_limit():
    # An answer that never came is an error, not a closed port. Windows takes two seconds to
    # refuse a closed port here, and PowerShell needs its own start.
    shut = closed_port()
    results, _ = await validate(
        {"type": "port", "target": f"127.0.0.1:{shut}", "timeout_seconds": 1},
        {"type": "http", "target": f"http://127.0.0.1:{shut}/", "timeout_seconds": 1})
    port, page = results[f"127.0.0.1:{shut}"], results[f"http://127.0.0.1:{shut}/"]
    assert (port["status"], port["error"]) == ("fail", "port closed")
    # Refused (7), or given up by curl itself at the check's limit (28): its own answer either way.
    assert page["status"] == "fail"
    assert page["error"].startswith(("curl failed (exit 7)", "curl failed (exit 28)"))


def test_a_save_is_checked_with_the_values_it_will_have(tmp_path, monkeypatch):
    monkeypatch.delenv("ODIN_828_ABSENT", raising=False)
    monkeypatch.setenv("ODIN_828_TOKEN", "O'Brien")
    config = tmp_path / "config.yml"
    name = ("personality", "custom_name")
    config.write_text("personality:\n  custom_name: 'prior'\n")
    persistence.patch_config_paths([(name, "'${ODIN_828_TOKEN}'")], path=config,
                                   staged_env={"ODIN_828_TOKEN": "pending"})
    assert "${ODIN_828_TOKEN}" in config.read_text() and "pending" not in config.read_text()
    monkeypatch.setenv("ODIN_828_TOKEN", "pending")
    assert load_config(config).personality.custom_name == "'pending'"

    original = 'timezone: "${ODIN_828_ABSENT}"\n'
    config.write_text(original)
    with pytest.raises(persistence.ConfigPersistError, match="unset environment variable"):
        persistence.patch_config_paths([(("timezone",), "${ODIN_828_ABSENT}")], path=config)
    assert config.read_text() == original
    persistence.patch_config_paths([(("logging", "level"), "DEBUG")], path=config)
    assert "DEBUG" in config.read_text() and "${ODIN_828_ABSENT}" in config.read_text()


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_a_webhook_save_changes_its_own_row_only(tmp_path, newline):
    config = tmp_path / "config.yml"
    first = ("# kept\noutbound_webhooks:\n  targets:\n"
             "  - name:   one  # by hand\n    url: https://example.invalid/one\n").replace(
                 "\n", newline)
    second = "  - id: second\n    name: two\n    url: https://example.invalid/two\n".replace(
        "\n", newline)
    config.write_bytes((first + second).encode())
    for name in ("deux", "zwei"):  # the lock and the file are free again after each
        persistence.patch_webhook_targets(
            [{"id": "second", "name": name}], changed_fields={"second": ({"name"}, {"name"})},
            path=config)
        assert config.read_bytes() == (first + second.replace("two", name, 1)).encode()
    assert [row.name for row in load_config(config).outbound_webhooks.targets] == ["one", "zwei"]
    persistence.patch_webhook_targets(
        [], changed_fields={}, delete_ids=["second"], path=config)
    assert config.read_bytes() == first.encode()
