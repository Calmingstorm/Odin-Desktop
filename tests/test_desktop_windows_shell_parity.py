"""Exercise Desktop's Windows shell and validation routes without a Windows kernel."""
from __future__ import annotations

import base64
import importlib.util
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.desktop import platform
from src.desktop.platform import macos_jobs, windows_validate
from src.desktop.platform.variants import windows_variant
from src.tools import command_shell, local_supervisor, post_validation, ssh
from src.tools.windows_host import calls
from src.tools.windows_host import windows_validate as pc


@pytest.fixture
def shell(monkeypatch):
    """Use the real command builders and CreateProcess sizing, not native handles."""
    monkeypatch.setattr(platform, "win32", SimpleNamespace(), raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    for name, stub in (("windows_process", SimpleNamespace(job_process_ids=None)),
                       ("windows_files", SimpleNamespace(user_sid=None))):
        monkeypatch.setitem(sys.modules, f"src.desktop.platform.{name}", stub)
    for name in ("windows_ssh", "windows_exec"):
        fullname = f"src.desktop.platform.{name}"
        spec = importlib.util.find_spec(fullname)
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, fullname, module)
        spec.loader.exec_module(module)
    monkeypatch.setattr(command_shell, "resolve_local_shell", module.resolve_local_shell)
    monkeypatch.setattr(module, "spawn", AsyncMock())
    return module


def script(argv):
    assert argv[-2] == "-EncodedCommand"
    return base64.b64decode(argv[-1]).decode("utf-16-le")


def test_script_block_is_data_and_only_ssh_limits_the_exit_status(shell):
    command = "param($n='O''Brien')\nbegin { $n }\nend { cmd /c exit 256 } # ’"
    foreground = shell.shell_argv(command)
    job = shell.shell_argv(command, job=True)
    remote = calls.powershell_call(command).request
    assert remote["text"] == command
    assert "Windows exit code" in remote["run"]
    for argv in (foreground, job):
        source = script(argv)
        assert source.endswith(calls.OPENING + "$__odin_text=" + calls.ps_quote(command)
                               + ";" + calls.LOCAL_RUN)
        assert "Windows exit code" not in source
        assert "NativeCommandError" in source and "EndOffset" in source
    assert shell.FOREGROUND_HELPER in subprocess.list2cmdline(foreground)
    assert shell.FOREGROUND_HELPER not in subprocess.list2cmdline(job)


@pytest.mark.parametrize("job", [False, True])
async def test_old_length_commands_survive_the_extra_wrapper_without_losing_text(shell, job):
    command = "Write-Output '" + "ab'’" * 2600 + "end'"
    env = {"OTHER": "unchanged"}
    await shell.spawn_shell(command, job=job, env=env)
    (argv,), options = shell.spawn.call_args
    assert len(subprocess.list2cmdline(argv)) < 32767
    assert (shell.FOREGROUND_HELPER in subprocess.list2cmdline(argv)) is not job
    assert env == {"OTHER": "unchanged"}
    name, = options["env"].keys() - env.keys()
    assert options["env"][name] == command
    assert f"$__odin_text=$env:{name};$env:{name}=$null;" + calls.LOCAL_RUN in script(argv)


async def test_overlong_windows_command_is_not_a_nonzero_exit(shell):
    result = await shell.run_local_command("x" * 13000)
    shell.spawn.assert_not_awaited()
    assert isinstance(result[1], command_shell.CommandUnavailable)
    check = post_validation.Check(type="command", target="x", compare="exit_nonzero")
    assert post_validation._evaluate(check, *result)[0] == "error"


@pytest.mark.parametrize("system", ["windows", "linux", "macos"])
async def test_launch_failure_cannot_satisfy_exit_nonzero_on_any_desktop(system, monkeypatch,
                                                                        request):
    if system == "windows":
        shell = request.getfixturevalue("shell")
        runner = shell.run_local_command
        shell.spawn.side_effect = OSError("CreateProcess refused the line")
    else:
        runner = macos_jobs.run_local_command if system == "macos" else ssh.run_local_command
        owner = macos_jobs if system == "macos" else local_supervisor
        monkeypatch.setattr(owner, "create_supervised_shell", AsyncMock(side_effect=OSError("no")))

    async def execute(address, command, user, **options):
        code, output = await runner(command)
        assert isinstance(output, command_shell.CommandUnavailable)
        return code, output

    report = await post_validation.run_bundle(
        [{"type": "command", "target": "exit 7", "compare": "exit_nonzero"}],
        bundle_name="unstarted", default_host="home", exec_command=execute,
        resolve_host=lambda alias: ("127.0.0.1", "user", system))
    assert report.verdict == "error" and report.errored == 1
    assert "Local exec error" in report.checks[0].error


async def test_local_windows_validation_and_three_remote_systems(shell, monkeypatch):
    router = windows_variant("src.desktop.platform.windows_validate:build_command", system="win32")
    monkeypatch.setattr(post_validation, "_build_command", router(post_validation._build_command))
    hosts = {"home": ("127.0.0.1", "user", "linux"), "pc": ("192.0.2.1", "user", "windows"),
             "linux": ("192.0.2.2", "user", "linux"), "mac": ("192.0.2.3", "user", "macos")}
    sent = {}

    async def execute(address, command, user, **options):
        sent[address] = command
        return 0, "PRESENT"

    token = windows_validate.VALIDATION_HOSTS.set((lambda name: name == "home", "home"))
    try:
        report = await post_validation.run_bundle(
            [{"type": "process", "target": "MyApp", "host": host}
             for host in (None, "pc", "linux", "mac")],
            bundle_name="mixed", default_host="home", resolve_host=hosts.get, exec_command=execute)
    finally:
        windows_validate.VALIDATION_HOSTS.reset(token)
    assert report.passed == 4
    check = post_validation.Check(type="process", target="MyApp")
    assert sent["192.0.2.1"] == pc.windows_probe(check)
    assert shell.FOREGROUND_HELPER not in sent["192.0.2.1"]
    assert shell.FOREGROUND_HELPER in sent["127.0.0.1"]
    for texts in pc.OURS:
        for text in texts:
            assert calls.ps_quote(text) in sent["127.0.0.1"]
    for address in ("192.0.2.2", "192.0.2.3"):
        assert "pgrep" in sent[address] and "Get-CimInstance" not in sent[address]


def test_interpreters_and_catalog_follow_the_target(shell):
    hosts = {"home": ("localhost", "user", "linux"), "pc": ("192.0.2.1", "user", "windows"),
             "linux": ("192.0.2.2", "user", "linux"), "mac": ("192.0.2.3", "user", "macos")}
    executor = SimpleNamespace(_resolve_host=hosts.get)
    for name, (address, _, os_name) in hosts.items():
        assert os_name in shell.supported_host_os(address)
        default = "powershell" if name in {"home", "pc"} else "bash"
        assert shell.default_interpreter(executor, name) == default
        assert default in shell.interpreters_for(executor, name)
    tools = [{"name": name, "description": "Body\n\n[affordances: test]"}
             for name in ("run_command", "run_command_multi", "manage_process", "validate_action")]
    decorated = shell.apply_shell_contracts(tools)
    assert shell.apply_shell_contracts(decorated) == decorated
    for tool in decorated:
        assert "PowerShell" in tool["description"].split(";", 1)[1]
        assert tool["description"].endswith("\n\n[affordances: test]")
