"""Exercise the PC routes of all three clients, without a network or a Win32 loader."""

from __future__ import annotations

import importlib.util
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.config.schema import ToolHost, ToolsConfig
from src.desktop.platform import macos_desktop
from src.tools import executor as engine
from src.tools.hosts import HostEnrollmentManager, HostRegistry
from src.tools.windows_host.calls import WindowsCall
from tests.desktop_adapters.tools_cases import ToolExecutor, owner_fixture
from tests.test_windows_host_enrollment import _facts, _tested


@pytest.fixture
def routes(monkeypatch):
    """Load the real variant with OS bindings replaced only at the local system boundary."""
    prefix = "src.desktop.platform."
    local = AsyncMock(return_value=(0, "local"))
    ssh = AsyncMock(return_value=(0, "remote"))
    modules = {
        "windows_exec": SimpleNamespace(
            default_interpreter=lambda *_: "powershell", interpreters_for=lambda *_: {"powershell"},
            SCRIPT_EXTENSIONS={"powershell": ".ps1"}, local_host_test=AsyncMock(),
            run_local_command=local, run_local_script=AsyncMock(),
            supported_host_os=lambda _: {"linux", "macos", "windows"}, unsupported_interpreter=None,
        ),
        "windows_helpers": SimpleNamespace(probe=AsyncMock()),
        "windows_jobs": SimpleNamespace(WindowsProcessRegistry=None, create_job_shell=None),
        "windows_remote": SimpleNamespace(run_ssh_command=ssh),
        "windows_ssh": SimpleNamespace(known_hosts_option=lambda p: f'UserKnownHostsFile="{p}"'),
        "windows_validate": SimpleNamespace(POWERSHELL_START=4, VALIDATION_HOSTS=None),
    }
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, prefix + name, module)
    spec = importlib.util.find_spec(prefix + "windows_tools")
    variant = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(variant)
    return variant


@pytest.fixture
def executor(tmp_path):
    with owner_fixture(tmp_path / "owner"):
        registry = HostRegistry({
            "here": ToolHost(address="127.0.0.1", os="windows"),
            "pc": ToolHost(address="192.0.2.1", os="windows"),
            "unix": ToolHost(address="192.0.2.2", os="linux"),
        }, trust_dir=tmp_path / "trust")
        ex = ToolExecutor(config=ToolsConfig(), host_registry=registry)
        ex.readiness["run_script"] = True
        yield ex


@pytest.mark.parametrize("client", ["windows", "macos"])
async def test_enrollment_uses_the_same_pc_probe(client, routes, tmp_path, monkeypatch):
    module = routes if client == "windows" else macos_desktop
    monkeypatch.setattr(HostEnrollmentManager, "_test", module.host_test)
    assert await _tested(monkeypatch, tmp_path, 0, _facts(python="python.exe", version="3.12")) == (
        True, "windows", "authentication and platform verified: PowerShell 5.1, Python 3.12",
    )
    routes.local_host_test.assert_not_awaited()


async def test_local_windows_enrollment_uses_the_local_probe(routes, tmp_path, monkeypatch):
    monkeypatch.setattr("src.tools.hosts.control.validate_host_details",
                        routes.validate_host_details)
    monkeypatch.setattr(HostEnrollmentManager, "_test", routes.host_test)
    routes.local_host_test.return_value = (0, "odin-host-test windows\r\n")
    manager = HostEnrollmentManager(HostRegistry({}, trust_dir=tmp_path))
    candidate = await manager.prepare("here", {
        "address": "localhost", "os": "windows", "confirm_local": True,
    }, allow_tofu=False)
    result = (await manager.test(candidate.token)).test_result
    routes.local_host_test.assert_awaited_once_with(15)
    assert result["ok"] and result["platform"] == "windows"


def test_previous_local_windows_accounts_and_new_pc_accounts(routes):
    for user in ("build-", "build."):
        details = routes.validate_host_details(
            "here", {"os": "windows", "address": "localhost", "ssh_user": user},
        )
        assert details["ssh_user"] == user
    assert routes.validate_host_details("pc", {
        "os": "windows", "address": "pc.test", "ssh_user": "OFFICE\\Zoë Müller",
    })["ssh_user"] == "OFFICE/Zoë Müller"


async def test_this_pc_uses_the_local_runner_but_ssh_pcs_use_the_shared_transport(routes, executor):
    executor._exec_on_windows = AsyncMock(return_value=(0, "pc"))
    for alias, text in (("here", "local"), ("pc", "pc"), ("unix", "remote")):
        target = executor.host_registry.get(alias)
        assert await routes.exec_command(
            executor, target.address, "fixture", target=target, machine_reply=True,
        ) == (0, text)
    routes.run_local_command.assert_awaited_once()
    executor._exec_on_windows.assert_awaited_once()
    assert executor._exec_on_windows.await_args.args[0].alias == "pc"
    assert executor._exec_on_windows.await_args.args[-1] is False
    assert routes.remote_ssh.await_count == 1
    assert routes.remote_ssh.await_args.kwargs["machine_reply"] is True


@pytest.mark.parametrize("alias", ["pc", "unix"])
async def test_windows_script_routing_uses_the_targets_default(routes, executor, alias):
    executor._exec_command = AsyncMock(return_value=(0, "ok"))
    result = await routes.handle_run_script(
        executor.system_tools, {"host": alias, "script": "echo x"},
    )
    assert result == ("ok", 0)
    sent = executor._exec_command.await_args.args[1]
    if alias == "pc":
        assert isinstance(sent, WindowsCall)
    else:
        assert 'bash "$TMPF"' in sent
    routes.run_local_script.assert_not_awaited()


async def test_validation_pins_pc_before_an_alias_changes_platform(executor, monkeypatch):
    registry = executor.host_registry
    acquire = executor._acquire_host

    def acquire_then_replace(alias):
        lease = acquire(alias)
        registry.publish({"pc": ToolHost(address="192.0.2.3", os="linux")})
        return lease

    monkeypatch.setattr(executor, "_acquire_host", acquire_then_replace)
    executor._exec_command = AsyncMock(return_value=(0, "OPEN"))
    result = await executor.execute("validate_action", {
        "format": "json", "checks": [{"host": "pc", "type": "port", "target": "8080"}],
    })
    assert result.ok and json.loads(result.output)["checks"][0]["status"] == "pass"
    call = executor._exec_command.await_args
    assert "TcpClient" in call.args[1]
    assert call.kwargs["target"].address == "192.0.2.1"
    assert call.kwargs["machine_reply"] is True
    assert engine._host_lease_ctx.get() is None and not registry.has_active_leases("pc")
