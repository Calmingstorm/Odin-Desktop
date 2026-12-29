"""Desktop governor routing. Only the inert transport sees a command, never a shell.

The shared reader's full classification corpus lives in test_windows_host_safety.
"""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.desktop.platform import windows_safety as win
from src.desktop.platform.variants import darwin_variant, windows_variant
from src.tools.executor import ToolExecutor, _host_lease_ctx
from src.tools.risk_classifier import CommandGovernor
from src.tools.windows_host.windows_safety import check_for_windows


def _executor(address="127.0.0.1", owner=False, os="linux", **settings):
    target = SimpleNamespace(alias="lab", address=address, os=os)
    executor = ToolExecutor.__new__(ToolExecutor)
    executor.command_governor = CommandGovernor(**settings)
    executor._permission_manager = SimpleNamespace(is_owner=lambda _: owner)
    executor.host_registry = SimpleNamespace(get=lambda *a, **kw: target)
    return executor


@pytest.mark.parametrize("address", ["127.0.0.1", "localhost", "::1"])
def test_local_route_retains_settings_stats_and_admin_warning(address, caplog):
    executor = _executor(address, True)
    with caplog.at_level(logging.WARNING):
        allowed, denial, note = win.govern_command(executor, "Stop-Computer", "lab")
    assert allowed and not denial and "admin override" in note
    assert "admin override, critical" in caplog.text
    assert executor.command_governor.stats.get_summary()["allowed_high_risk"] == 1
    executor.command_governor._admin_can_override = False
    assert not win.govern_command(executor, "Stop-Computer", "lab")[0]
    assert executor.command_governor.stats.get_summary()["blocked"] == 1


def test_remote_unknown_and_disabled_routes(monkeypatch):
    executor = _executor("192.0.2.1")
    assert win.govern_command(executor, "Stop-Computer", "lab") == (True, "", "")
    executor.host_registry.get = lambda *a, **kw: None
    assert win.govern_command(executor, "ready", "missing") == (True, "", "")
    executor.command_governor = None
    monkeypatch.setattr(win, "check_for_windows",
                        lambda *a, **kw: pytest.fail("disabled governor classified"))
    assert win.govern_command(executor, "ready", "localhost") == (True, "", "")


@pytest.mark.parametrize("address", ["127.0.0.1", "localhost", "::1"])
def test_direct_local_address_validation_route(address):
    executor = _executor()
    executor.host_registry.get = lambda *a, **kw: None
    assert not win.govern_command(executor, "Stop-Computer", address)[0]


def test_lease_address_wins_registry():
    executor = _executor("192.0.2.1")
    target = SimpleNamespace(alias="lab", address="127.0.0.1")
    lease = _host_lease_ctx.set(SimpleNamespace(target=target))
    try:
        for host in (target.alias, target.address):
            assert not win.govern_command(executor, "Stop-Computer", host)[0]
    finally:
        _host_lease_ctx.reset(lease)


def test_remote_target_alias_spelled_localhost_is_remote():
    executor = _executor("192.0.2.1")
    assert win.govern_command(executor, "Stop-Computer", "localhost") == (True, "", "")
    target = SimpleNamespace(alias="localhost", address="192.0.2.1", os="linux")
    lease = _host_lease_ctx.set(SimpleNamespace(target=target))
    try:
        assert win.govern_command(executor, "Stop-Computer", "localhost") == (True, "", "")
    finally:
        _host_lease_ctx.reset(lease)


@pytest.mark.parametrize("command", [
    "Write-Output ready", "Stop-Computer", "python tool.py", "git.exe push --force origin main",
    "Write-Output 'no end", r"Get-Content C:\Users\fixture\.ssh\id_rsa",
])
@pytest.mark.parametrize("owner", [True, False])
@pytest.mark.parametrize("override", [True, False])
@pytest.mark.parametrize("policy", ["", "strict"])
@pytest.mark.parametrize("critical", [True, False])
@pytest.mark.parametrize("exfil", [True, False])
def test_local_decision_matches_odin(command, owner, override, policy, critical, exfil):
    settings = dict(admin_can_override=override, host_overrides={"lab": policy},
                    block_critical=critical, block_exfil=exfil)
    expected = check_for_windows(CommandGovernor(**settings), "command", command,
                                 user_tier="admin" if owner else None, host="lab")
    allowed, denial, note = win.govern_command(_executor(owner=owner, **settings), command, "lab")
    assert allowed is expected.allowed
    assert denial == ("" if expected.allowed else expected.denial_message())
    if allowed and expected.risk.value in ("high", "critical"):
        assert expected.reason in note and expected.risk.value in note
    else:
        assert note == ""


def test_only_local_windows_uses_the_variant_reader(monkeypatch):
    from unittest.mock import Mock

    check = Mock(wraps=check_for_windows)
    monkeypatch.setattr(win, "check_for_windows", check)
    executor = _executor(owner=True)
    assert win.govern_command(executor, "ready", "lab")[0]
    check.assert_called_once_with(executor.command_governor, "command", "ready",
                                  user_tier="admin", host="lab")
    remote = _executor("192.0.2.1", os="windows")
    assert not win.govern_command(remote, "Stop-Computer", "lab")[0]
    assert check.call_count == 1  # The remote call reached the original executor instead.


@pytest.mark.parametrize("local", [True, False])
@pytest.mark.parametrize("text,kind,allowed", [
    ("$x[0] = python tool.py", "command", False),
    ("& “python” tool.py", "command", False),
    ("@'\npython tool.py\nit's text\n'@", "command", True),
    ("cmd /c 'if exist a.txt python tool.py'", "command", False),
    ('cmd /c start "My title" python tool.py', "command", False),
    ("it's done", "command", False),
    ("it's done", "input", True),
    ("python tool.py", "input", False),
    ("python = 'a name'", "command", False),
    ("python = 'a name'", "script", True),
])
def test_windows_routes_share_odins_reader(local, text, kind, allowed):
    executor = _executor("localhost" if local else "192.0.2.1", os="windows",
                         host_overrides={"lab": "strict"})
    route = windows_variant("src.desktop.platform.windows_safety:govern_command", system="win32")(
        ToolExecutor._govern_command)
    assert route(executor, text, "lab", kind=kind)[0] is allowed
    assert executor.command_governor.stats.get_summary()["blocked"] == int(not allowed)


@pytest.mark.parametrize("system", ["win32", "darwin"])
def test_remote_windows_lease_uses_executor_and_preserves_kind(system):
    executor = _executor("localhost")
    target = SimpleNamespace(alias="lab", address="192.0.2.1", os="windows")
    route = windows_variant("src.desktop.platform.windows_safety:govern_command", system=system)(
        darwin_variant("src.desktop.platform.macos_safety:govern_command", system=system)(
            ToolExecutor._govern_command))
    lease = _host_lease_ctx.set(SimpleNamespace(target=target))
    try:
        assert not route(executor, "Stop-Computer", "lab")[0]
        assert route(executor, "it's done", "lab", kind="input") == (True, "", "")
        assert route(executor, "Stop-Computer", "lab", kind="script") == (True, "", "")
    finally:
        _host_lease_ctx.reset(lease)


@pytest.mark.asyncio
@pytest.mark.parametrize("override", [True, False])
async def test_actual_executor_signed_audit(tmp_path, monkeypatch, caplog, override):
    from src.audit.logger import AuditLogger
    from src.config.schema import GovernorConfig, ToolsConfig
    from src.discord.tool_loop import ToolLoopRunner
    from tests.desktop_adapters.tools_cases import ToolExecutor, owner_fixture, owner_id

    config = ToolsConfig(hosts={"lab": {"address": "127.0.0.1"}}, default_host="lab",
                         governor=GovernorConfig(owner_can_override=override))
    with owner_fixture(tmp_path) as state:
        executor = ToolExecutor(config)
        monkeypatch.setattr(executor, "_govern_command", win.govern_command.__get__(executor))
        transport = AsyncMock(return_value=(0, "inert transport"))
        executor._exec_command = transport
        inputs = {"host": "lab", "command": "Stop-Computer"}
        with caplog.at_level(logging.WARNING):
            result = await executor.execute("run_command", inputs, user_id=owner_id())
        assert result.ok is override and transport.await_count == int(override)
        assert ("admin override, critical" in caplog.text) is override
        runner = ToolLoopRunner.__new__(ToolLoopRunner)
        path = state.paths.data_dir / "windows-governor-audit.jsonl"
        runner._audit = AuditLogger(str(path), hmac_key="fixture-signing-key" * 2)
        turn = SimpleNamespace(message=SimpleNamespace(author=SimpleNamespace(id=owner_id()),
                               channel=SimpleNamespace(id="fixture"), id="turn"), iteration=1)
        await runner._audit_tool_outcome(
            turn, "run_command", inputs, result.output, 1, None if result.ok else result.error,
            result, call_id="fixture-call",
        )
        integrity = await runner._audit.verify_integrity()
        assert integrity["valid"] and integrity["verified"] >= 2
        assert integrity["unsigned_prefix"] == 0
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        execution = next(row for row in rows if row.get("tool_name") == "run_command")
        assert execution.get("_hmac")
        assert ("admin override" in execution["result_summary"]) is override
        assert execution["risk_level"] == "low"  # pinned POSIX audit classifier
