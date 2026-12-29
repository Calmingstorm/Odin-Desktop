"""Attempt-scoped Desktop MCP cancellation using gated local connections."""

import asyncio
from types import SimpleNamespace

import pytest

from src.tools.mcp import manager as manager_mod
from src.tools.mcp.client import DiscoveryResult, ToolRecord
from src.tools.mcp.errors import MCPConnectError
from src.tools.mcp.manager import MCPManager

SERVERS = {"slow": {"command": "stub", "transport": "stdio"}}


class Probe:
    def __init__(self):
        self.connect_gate = asyncio.Event()
        self.listing = asyncio.Event()
        self.list_gate = asyncio.Event()
        self.disconnecting = asyncio.Event()
        self.disconnect_gate = asyncio.Event()
        self.disconnect_gate.set()
        self.disconnected = False
        self.fail = False
        self.late_listing = False

    async def connect(self):
        await self.connect_gate.wait()
        if self.fail:
            raise MCPConnectError("offline")

    async def discover_tools(self):
        self.listing.set()
        try:
            await self.list_gate.wait()
        except asyncio.CancelledError:
            if not self.late_listing:
                raise
        return DiscoveryResult(tools=[ToolRecord("echo", "test", {"type": "object"})])

    async def disconnect(self):
        self.disconnecting.set()
        await self.disconnect_gate.wait()
        self.disconnected = True

    def status(self):
        return {}


@pytest.fixture
async def harness():
    attempts = []

    def create(*args, **kwargs):
        attempts.append(Probe())
        return attempts[-1]

    manager = MCPManager(connection_factory=create)
    await manager.load_desired_state(enabled=True, servers=SERVERS)
    try:
        yield manager, attempts
    finally:
        for probe in attempts:
            probe.disconnect_gate.set()
        await manager.shutdown()


def row(manager):
    return manager.get_status()["servers"][0]


def attempt_id(status):
    assert status["state"] == "connecting"
    assert type(status["startup_elapsed_ms"]) is int and status["startup_elapsed_ms"] >= 0
    assert isinstance(status["startup_id"], str) and status["startup_id"]
    assert "retry_pending" not in status
    return status["startup_id"]


async def test_nonblocking_status_cancel_and_reconnect(harness, monkeypatch):
    manager, attempts = harness
    now = 100.0
    monkeypatch.setattr(manager_mod, "time", SimpleNamespace(monotonic=lambda: now))
    await manager.start(wait_for_first_attempt=False)
    first = attempt_id(row(manager))
    now += 2.125
    assert row(manager)["startup_elapsed_ms"] == 2125
    assert not await manager.cancel_start("missing", first)
    assert not await manager.cancel_start("slow", "stale")
    assert attempt_id(row(manager)) == first
    assert await manager.cancel_start("slow", first)
    assert attempts[0].disconnected
    assert not await manager.cancel_start("slow", first)
    assert row(manager)["state"] == "cancelled"
    assert "startup_id" not in row(manager) and "startup_elapsed_ms" not in row(manager)
    assert manager.desired_servers() == SERVERS
    await manager.load_desired_state(enabled=True, servers=SERVERS)
    await manager.refresh_server_tools("slow")
    assert len(attempts) == 1 and row(manager)["state"] == "cancelled"

    result = await manager.reconnect_server("slow", wait_for_first_attempt=False)
    second = attempt_id(result["servers"][0])
    assert second != first and row(manager)["startup_elapsed_ms"] == 0
    assert not await manager.cancel_start("slow", first)
    attempts[1].connect_gate.set()
    attempts[1].list_gate.set()
    async with asyncio.timeout(2):
        await attempts[1].listing.wait()
    assert row(manager)["state"] == "connected" and "startup_id" not in row(manager)
    assert not await manager.cancel_start("slow", second)
    assert manager.has_tool("mcp_slow_echo")


@pytest.mark.parametrize("action", ["start", "global", "server"])
async def test_explicit_restart_or_reenable_resumes_cancelled_server(harness, action):
    manager, attempts = harness
    await manager.start(wait_for_first_attempt=False)
    first = attempt_id(row(manager))
    assert await manager.cancel_start("slow", first)
    if action == "start":
        await manager.start(wait_for_first_attempt=False)
    else:
        disabled = {"slow": {**SERVERS["slow"], "enabled": False}}
        for enabled in (False, True):
            change = manager.stage_desired_state(
                enabled=enabled or action == "server",
                servers=SERVERS if enabled or action == "global" else disabled,
            )
            await manager.finish_desired_state(change, wait_for_first_attempt=False)
    assert attempt_id(row(manager)) != first and len(attempts) == 2


async def test_automatic_retry_gets_fresh_identity_within_generation(harness, monkeypatch):
    manager, attempts = harness
    monkeypatch.setattr(manager_mod, "_BACKOFF_BASE_S", 0.01)
    await manager.start(wait_for_first_attempt=False)
    original = row(manager)
    first = attempt_id(original)
    attempts[0].fail = True
    attempts[0].connect_gate.set()
    async with asyncio.timeout(2):
        await attempts[0].disconnecting.wait()
        assert row(manager)["state"] == "error" and "startup_id" not in row(manager)
        assert row(manager)["retry_pending"] is True
        assert not await manager.cancel_start("slow", first)
        while len(attempts) < 2:
            await asyncio.sleep(0.005)
    retry = attempt_id(row(manager))
    assert retry != first and row(manager)["generation"] == original["generation"]
    assert not await manager.cancel_start("slow", first)
    assert await manager.cancel_start("slow", retry)
    assert row(manager)["state"] == "cancelled" and not row(manager)["last_error"]
    assert "retry_pending" not in row(manager)
    assert manager._servers["slow"].supervisor is None


async def test_invalid_configuration_is_not_a_pending_retry(harness):
    manager, attempts = harness
    await manager.load_desired_state(enabled=True, servers={"invalid": {"command": ""}})
    await manager.start(wait_for_first_attempt=False)
    assert row(manager)["state"] == "error" and not attempts
    assert "retry_pending" not in row(manager)


@pytest.mark.parametrize("operation", ["load", "finish", "reconnect"])
async def test_default_wait_can_be_interrupted_under_lifecycle_lock(harness, operation):
    manager, attempts = harness
    await manager.start(wait_for_first_attempt=False)
    first = attempt_id(row(manager))
    changed = {"slow": {**SERVERS["slow"], "args": ["new"]}}
    if operation == "load":
        launch = manager.load_desired_state(enabled=True, servers=changed)
    elif operation == "finish":
        transition = manager.stage_desired_state(enabled=True, servers=changed)
        launch = manager.finish_desired_state(transition)
    else:
        launch = manager.reconnect_server("slow")
    pending = asyncio.create_task(launch)
    async with asyncio.timeout(2):
        while len(attempts) < 2:
            await asyncio.sleep(0)
        assert attempts[0].disconnected
        assert not await manager.cancel_start("slow", first)
        probe = attempts[1]
        probe.late_listing = True  # cancellation-resistant discovery returns a valid list
        probe.connect_gate.set()
        await probe.listing.wait()
        assert not pending.done()
        assert await manager.cancel_start("slow", attempt_id(row(manager)))
        await pending
    assert probe.disconnected and row(manager)["state"] == "cancelled"
    assert not manager.has_tool("mcp_slow_echo")


@pytest.mark.parametrize("action", ["shutdown", "replace"])
async def test_cancel_and_retirement_share_one_drain_even_if_caller_leaves(harness, action):
    manager, attempts = harness
    await manager.start(wait_for_first_attempt=False)
    first = attempt_id(row(manager))
    probe = attempts[0]
    probe.disconnect_gate.clear()
    cancel = asyncio.create_task(manager.cancel_start("slow", first))
    async with asyncio.timeout(2):
        await probe.disconnecting.wait()
        cancel.cancel()
        if action == "shutdown":
            retirement = asyncio.create_task(manager.shutdown())
        else:
            changed = {"slow": {**SERVERS["slow"], "args": ["new"]}}
            retirement = asyncio.create_task(
                manager.load_desired_state(
                    enabled=True, servers=changed, wait_for_first_attempt=False
                )
            )
        while row(manager)["state"] == "cancelled":
            await asyncio.sleep(0)
        assert not cancel.done() and not retirement.done()
        probe.disconnect_gate.set()
        with pytest.raises(asyncio.CancelledError):
            await cancel
        await retirement
    assert probe.disconnected and not await manager.cancel_start("slow", first)
    if action == "shutdown":
        assert row(manager)["state"] == "disabled" and len(attempts) == 1
    else:
        assert attempt_id(row(manager)) != first and len(attempts) == 2
