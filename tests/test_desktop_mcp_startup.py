"""Desktop MCP startup: isolated IPC, disposable profiles and local transports only."""

import asyncio
import os
import sys
import uuid

import pytest

from src.desktop.management import MethodError
from src.desktop.mcp import MCPService
from src.tools.mcp.manager import MCPManager
from tests.test_desktop_core_lifecycle import connect, request
from tests.test_desktop_mcp import StubConnection, harness, save  # noqa: F401 - pytest fixture
from tests.test_desktop_services_core import connected  # noqa: F401 - pytest fixture


@pytest.mark.skipif(os.name != "posix", reason="Unix socket IPC and signal-0 liveness probe")
async def test_cancel_reaps_starting_stdio_through_core_ipc(connected, tmp_path):  # noqa: F811
    core, reader, writer, welcome = connected
    assert "mcp.cancel_start" in welcome["capabilities"]
    other, client, _ = await connect(core.socket_path)
    try:
        # A real child reads the first protocol question, then deliberately
        # withholds its answer. It exits on stdin closure during teardown.
        receipt = tmp_path / "probe"
        script = (
            "import os, pathlib, sys\n"
            "assert sys.stdin.readline()\n"
            "pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))\n"
            "sys.stdin.read()\n"
        )
        assert (await request(reader, writer, "mcp.set_global_enabled", {"enabled": True}))["ok"]
        saved = await request(reader, writer, "mcp.save", {
            "name": "slow", "command": sys.executable, "args": ["-c", script, str(receipt)],
        }, timeout=5)
        assert saved["ok"] and saved["result"]["saved"]
        row, = saved["result"]["servers"]
        assert row["state"] == "connecting" and row["startup_id"]
        assert type(row["startup_elapsed_ms"]) is int and row["startup_elapsed_ms"] >= 0
        async with asyncio.timeout(5):
            while not receipt.exists() or not receipt.read_text():
                await asyncio.sleep(0.01)
        pid = int(receipt.read_text())
        os.kill(pid, 0)
        assert (await request(other, client, "skills.list", timeout=3))["ok"]
        snapshot = await request(other, client, "mcp.status", timeout=3)
        current, = snapshot["result"]["servers"]
        assert current["startup_id"] == row["startup_id"]
        assert current["startup_elapsed_ms"] > row["startup_elapsed_ms"]
        before = core.paths.config_file.read_bytes()
        params = {"name": "slow", "startup_id": current["startup_id"]}
        command_id = str(uuid.uuid4())
        cancelled = await request(other, client, "mcp.cancel_start", params, command_id, timeout=5)
        assert cancelled["ok"], cancelled
        result = cancelled["result"]
        assert result["revision"] == saved["result"]["revision"]
        assert core.paths.config_file.read_bytes() == before
        stopped, = result["servers"]
        assert stopped["state"] == "cancelled" and stopped["enabled"]
        assert "startup_id" not in stopped and "startup_elapsed_ms" not in stopped
        assert not result["published_tool_count"]
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)

        retry = await request(reader, writer, "mcp.reconnect", {"name": "slow"}, timeout=5)
        attempt, = retry["result"]["servers"]
        assert attempt["state"] == "connecting" and attempt["startup_id"] != params["startup_id"]
        # A duplicate ID replays its receipt. A new command for the old attempt
        # must fail, not reach the next supervisor with the same server name.
        assert await request(other, client, "mcp.cancel_start", params, command_id) == cancelled
        stale = await request(other, client, "mcp.cancel_start", params)
        assert stale["error"]["code"] == "stale_binding"
        latest = await request(reader, writer, "mcp.list")
        assert latest["result"]["servers"][0]["startup_id"] == attempt["startup_id"]
        assert (await request(reader, writer, "mcp.cancel_start", {
            "name": "slow", "startup_id": attempt["startup_id"],
        }, timeout=5))["ok"]
    finally:
        client.close()
        await client.wait_closed()


@pytest.mark.parametrize("action", ["server", "global", "reload", "rollback"])
async def test_start_does_not_wait_for_discovery_and_can_be_cancelled(harness, action):  # noqa: F811
    service, _, _, _ = harness
    if action == "global":
        await service.handle("mcp.set_global_enabled", {"enabled": False})
    await save(service, enabled=action != "server")
    StubConnection.gate = asyncio.Event()
    async with asyncio.timeout(3):
        if action == "server":
            await service.handle("mcp.set_enabled", {"name": "stub", "enabled": True})
        elif action == "global":
            await service.handle("mcp.set_global_enabled", {"enabled": True})
        else:
            desired = service.settings.config.model_copy(deep=True)
            desired.mcp.servers["stub"].args = ["replacement"]
            change = service.prepare_settings(desired, [])
            change.apply()
            await change.finish()
            if action == "rollback":
                await change.rollback()
        row, = (await service.handle("mcp.list", {}))["servers"]
        assert row["state"] == "connecting" and not service.has_tool("mcp_stub_echo")
        connection = StubConnection.instances[-1]
        assert connection.connected
        await service.handle("mcp.cancel_start", {"name": "stub", "startup_id": row["startup_id"]})
        assert connection.disconnected and not service.has_tool("mcp_stub_echo")
        StubConnection.gate.set()
        await service.handle("mcp.reconnect", {"name": "stub"})
        while not service.has_tool("mcp_stub_echo"):
            await asyncio.sleep(0.01)


async def test_legacy_boot_cancel_and_explicit_import_preserve_credentials(harness):  # noqa: F811
    service, backend, _, _ = harness
    await save(service, env_set={"TEMP": "example-value"})
    service._marker_path("stub").unlink()
    await service.close()
    before = backend.values.copy()
    backend.locked = True
    StubConnection.gate = asyncio.Event()
    upgraded = MCPService(service.settings, manager=MCPManager(connection_factory=StubConnection))
    try:
        async with asyncio.timeout(3):
            await upgraded.start()
            row, = (await upgraded.handle("mcp.status", {}))["servers"]
            assert row["state"] == "connecting" and row["credential_migration"]
            assert not StubConnection.instances[-1].kwargs["env"]
            await upgraded.handle("mcp.cancel_start", {
                "name": "stub", "startup_id": row["startup_id"],
            })
            assert not upgraded._marker_path("stub").exists()
            backend.locked = False
            imported = await upgraded.handle("mcp.reconnect", {"name": "stub"})
            current, = imported["servers"]
            assert current["state"] == "connecting" and "credential_migration" not in current
            assert StubConnection.instances[-1].kwargs["env"] == {"TEMP": "example-value"}
            await upgraded.handle("mcp.cancel_start", {
                "name": "stub", "startup_id": current["startup_id"],
            })
            assert upgraded._credential_fields("stub") == {"env"} and backend.values == before
    finally:
        await upgraded.close()


async def test_cancel_cannot_revoke_connected_tools(harness):  # noqa: F811
    service, _, _, _ = harness
    await save(service)
    for params in ({}, {"startup_id": None}, {"startup_id": ""}, {"startup_id": 1},
                   {"startup_id": "x" * 129}, {"startup_id": "abc", "enabled": False}):
        with pytest.raises(MethodError) as refused:
            await service.handle("mcp.cancel_start", {"name": "stub", **params})
        assert refused.value.code == "bad_request"
    with pytest.raises(MethodError) as stale:
        await service.handle("mcp.cancel_start", {"name": "stub", "startup_id": uuid.uuid4().hex})
    assert stale.value.code == "stale_binding" and service.has_tool("mcp_stub_echo")
