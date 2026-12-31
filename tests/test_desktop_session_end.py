"""Real dbus-next behaviour on a throwaway bus inside the PID runner."""
import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest
from dbus_next import Message, MessageType
from dbus_next.aio import MessageBus

from src.desktop.session_end import CLIENT, SessionEndMonitor
from tests.desktop_fixtures.private_session_manager import CLIENT_PATH, NAME, PATH, Client, Manager


@pytest.fixture
def bus_address(monkeypatch):
    daemon = subprocess.Popen([
        "dbus-daemon", "--nofork", "--print-address=1", "--config-file=" + str(
            Path(__file__).parent / "desktop_fixtures/private-session.conf")],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    address = daemon.stdout.readline().strip()
    assert address.startswith("unix:")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", address)
    try:
        yield address
    finally:
        daemon.terminate()
        daemon.wait(timeout=5)
        daemon.stdout.close()
        daemon.stderr.close()


@pytest.mark.parametrize("unit", [
    rb"app-odin\x2ddesktop-1.scope",
    rb"app-odin\x2ddesktop@autostart.service",
    rb"app-odin\x2ddesktop@1234.service",
])
async def test_core_oom_scope_on_private_bus(bus_address, monkeypatch, unit):
    from src.desktop.oom_scope import protect_core

    bus = await MessageBus(bus_address=bus_address).connect()
    calls = []

    def manager(message):
        if message.member == "StartTransientUnit":
            calls.append(message)
            return Message.new_method_return(message, "o", ["/job/1"])

    bus.add_message_handler(manager)
    try:
        await bus.request_name("org.freedesktop.systemd1")
        group = b"0::/user.slice/user-1.slice/user@1.service/app.slice/" + unit
        monkeypatch.setattr(Path, "read_bytes", lambda self: group)
        await protect_core()
        call, = calls
        assert call.interface == "org.freedesktop.systemd1.Manager"
        assert call.path == "/org/freedesktop/systemd1"
        assert call.signature == "ssa(sv)a(sa(sv))"
        name, mode, properties, aux = call.body
        assert (name, mode, aux) == (f"app-odin-core-{os.getpid()}.scope", "fail", [])
        assert {key: value.value for key, value in properties} == {
            "Slice": "app.slice", "OOMPolicy": "continue", "PIDs": [os.getpid()],
        }
        group = b"0::/user.slice/app.slice/app-terminal-1.scope"
        await protect_core()
        group = b"0::/system.slice/example.service"
        await protect_core()
        assert len(calls) == 1
    finally:
        bus.disconnect()


async def test_core_oom_scope_unavailable_is_not_fatal(monkeypatch):
    from src.desktop.oom_scope import protect_core

    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    await protect_core()
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/nonexistent/test-bus")
    group = b"0::/user.slice/app.slice/app-odin-desktop-1.scope"
    monkeypatch.setattr(Path, "read_bytes", lambda self: group)
    await protect_core()


async def until(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
@pytest.mark.parametrize("member", ["EndSession", "Stop"])
async def test_cancel_runs_and_end_once_ack_after_cleanup(bus_address, member):
    bus = await MessageBus(bus_address=bus_address).connect()
    client, manager = Client(), Manager()
    bus.export(PATH, manager)
    bus.export(CLIENT_PATH, client)
    await bus.request_name(NAME)
    ends = []

    async def end():
        ends.append(True)

    monitor = SessionEndMonitor(end)
    monitor.start()
    try:
        await monitor.startup
        assert monitor.client_path == CLIENT_PATH
        assert manager.clients == [["odin-desktop", ""]]
        client.QueryEndSession(0)
        await until(lambda: len(client.responses) == 1)
        client.CancelEndSession()
        await asyncio.sleep(0.05)
        assert ends == []
        # Other senders and paths cannot end the app.
        monitor._signal(Message(message_type=MessageType.SIGNAL, sender=":other",
                                path=CLIENT_PATH, interface=CLIENT, member="Stop"))
        monitor._signal(Message(message_type=MessageType.SIGNAL, sender=bus.unique_name,
                                path="/Other", interface=CLIENT, member="Stop"))
        assert ends == []
        getattr(client, member)(*([0] if member == "EndSession" else []))
        await until(lambda: ends)
        client.EndSession(0)
        await asyncio.sleep(0.05)
        assert ends == [True]
        assert len(client.responses) == 1  # not yet done persisting app receipt
        await monitor.close()
        assert client.responses == [[True, ""], [True, ""]]
        assert not monitor.tasks
    finally:
        await monitor.close()
        bus.disconnect()


@pytest.mark.asyncio
async def test_missing_manager_fails_open_without_activating_service(bus_address):
    monitor = SessionEndMonitor(lambda: None)
    monitor.start()
    await monitor.startup
    assert monitor.bus is None
    assert monitor.client_path is None
    await monitor.close()


@pytest.mark.asyncio
async def test_missing_bus_does_not_start(monkeypatch):
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    monitor = SessionEndMonitor(lambda: None)
    monitor.start()
    assert monitor.startup is None
    await monitor.close()


@pytest.mark.asyncio
async def test_end_response_is_bounded_even_if_parent_never_finishes(bus_address, monkeypatch):
    bus = await MessageBus(bus_address=bus_address).connect()
    client = Client()
    bus.export(PATH, Manager())
    bus.export(CLIENT_PATH, client)
    await bus.request_name(NAME)
    monitor = SessionEndMonitor(lambda: asyncio.sleep(0))
    monitor.start()
    try:
        await monitor.startup
        # Shorten only the test's parent wait, leaving real D-Bus calls intact.
        original = asyncio.wait_for

        async def shortened(awaitable, timeout):
            return await original(awaitable, min(timeout, 0.1))

        monkeypatch.setattr("src.desktop.session_end.asyncio.wait_for", shortened)
        client.EndSession(0)
        await until(lambda: len(client.responses) == 1)
        assert monitor.ending
    finally:
        await monitor.close()
        bus.disconnect()


async def helper_process():
    return await asyncio.create_subprocess_exec(
        sys.executable, "-m", "src.desktop.session_end", env=os.environ.copy(),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)


@pytest.mark.asyncio
async def test_helper_exits_by_itself_when_there_is_no_session_manager(bus_address):
    # As on Plasma: nothing to watch, so it must not idle for the app's whole lifetime.
    helper = await helper_process()
    try:
        assert await asyncio.wait_for(helper.wait(), 10) == 0  # parent pipe still open
    finally:
        if helper.returncode is None:
            helper.kill()
            await helper.wait()


@pytest.mark.asyncio
async def test_registered_helper_stays_until_its_parent_pipe_closes(bus_address):
    bus = await MessageBus(bus_address=bus_address).connect()
    manager = Manager()
    bus.export(PATH, manager)
    bus.export(CLIENT_PATH, Client())
    await bus.request_name(NAME)
    helper = await helper_process()
    try:
        await until(lambda: manager.clients)
        await asyncio.sleep(0.5)
        assert helper.returncode is None
        helper.stdin.close()
        assert await asyncio.wait_for(helper.wait(), 10) == 0
    finally:
        if helper.returncode is None:
            helper.kill()
            await helper.wait()
        bus.disconnect()
