"""Odin 4.46.1 stdio startup cases beside Desktop's frozen MCP client suite."""

from __future__ import annotations

import asyncio
import json
import sys

import pytest

from src.tools.mcp import client as client_mod
from src.tools.mcp.client import MCPServerConnection
from src.tools.mcp.errors import MCPConnectError, MCPError, MCPTimeoutError
from tests.test_mcp_client_eras import FAKE, _stdio


def _slow(mode: str, seconds: float = 1.0) -> MCPServerConnection:
    code = (
        f"import runpy, sys, time; time.sleep({seconds}); sys.argv = ['x', {mode!r}]; "
        f"runpy.run_path({FAKE!r}, run_name='__main__')"
    )
    return MCPServerConnection("slow", "stdio", command=sys.executable, args=["-c", code])


class TestStdioEraDetection:
    async def test_silent_server_times_out_through_both_phases(self, monkeypatch):
        monkeypatch.setattr(client_mod, "_PROBE_TIMEOUT", 0.4)
        monkeypatch.setattr(client_mod, "STDIO_START_TIMEOUT", 0.8)
        conn = _stdio("silent")
        with pytest.raises(MCPTimeoutError, match="no reply to initialize within"):
            await conn.connect()
        assert not conn.connected

    @pytest.mark.parametrize("mode,era", [
        ("legacy", "legacy"),
        ("modern", "modern"),
        ("legacy-die-on-discover", "legacy"),
    ])
    async def test_a_server_that_is_still_starting_connects(self, monkeypatch, mode, era):
        """A server downloaded on launch may not be ready until after the probe wait."""
        monkeypatch.setattr(client_mod, "_PROBE_TIMEOUT", 0.2)
        conn = _slow(mode)
        await conn.connect()
        try:
            assert conn.era == era
            discovery = await conn.discover_tools()
            echo = next(t for t in discovery.tools if t.name == "echo")
            assert "echo: hi" in (await conn.call_tool(echo, {"text": "hi"})).text
        finally:
            await conn.disconnect()

    async def test_a_modern_server_without_a_shared_version_is_refused_when_slow_too(
        self, monkeypatch
    ):
        monkeypatch.setattr(client_mod, "_PROBE_TIMEOUT", 0.2)
        conn = _slow("modern-legacy-list")
        with pytest.raises(MCPConnectError, match="modern"):
            await conn.connect()
        assert not conn.connected

    async def test_a_slow_server_that_dies_ends_the_start_at_once(self, monkeypatch):
        monkeypatch.setattr(client_mod, "_PROBE_TIMEOUT", 0.2)
        conn = _slow("legacy-die-always", 0.6)
        async with asyncio.timeout(client_mod.STDIO_START_TIMEOUT / 2):
            with pytest.raises(MCPConnectError, match="fresh legacy initialization failed"):
                await conn.connect()


# Each request has its own timer so initialize can beat the discovery reply.
_UNHURRIED = """
import json, sys, threading
plan, lock = json.loads(sys.argv[1]), threading.Lock()
def say(request, reply):
    with lock:
        print(json.dumps({"jsonrpc": "2.0", "id": request, **reply}), flush=True)
for line in sys.stdin:
    message = json.loads(line)
    if plan.get(message["method"]):
        seconds, reply = plan[message["method"]]
        threading.Timer(seconds, say, (message["id"], reply)).start()
"""
MODERN = {"result": {"resultType": "complete", "supportedVersions": ["2026-07-28"],
                     "capabilities": {"tools": {}}}}
LEGACY = {"result": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                     "serverInfo": {"name": "s", "version": "1"}}}
UNKNOWN = {"error": {"code": -32601, "message": "Method not found"}}


class TestStdioStartLimit:
    """Either answer counts up to the one deadline shared by launch and handshake."""

    @staticmethod
    def _server(discover, initialize) -> MCPServerConnection:
        plan = json.dumps({"server/discover": discover, "initialize": initialize})
        return MCPServerConnection(
            "unhurried", "stdio", command=sys.executable, args=["-c", _UNHURRIED, plan])

    @pytest.mark.parametrize("discover,initialize,era", [
        ([0.5, MODERN], [0, UNKNOWN], "modern"),
        ([0.5, MODERN], None, "modern"),
        ([0.4, UNKNOWN], [0.5, LEGACY], "legacy"),
        (None, [0.5, LEGACY], "legacy"),
        ([0, UNKNOWN], [0.5, LEGACY], "legacy"),
    ], ids=["refused first", "never initialized", "both late", "never probed", "slow handshake"])
    async def test_it_connects_whichever_answer_comes_late(
        self, monkeypatch, discover, initialize, era
    ):
        monkeypatch.setattr(client_mod, "_PROBE_TIMEOUT", 0.2)
        conn = self._server(discover, initialize)
        await conn.connect()
        try:
            assert conn.era == era and conn.connected
            assert conn._pending == {}  # noqa: SLF001
        finally:
            await conn.disconnect()

    @pytest.mark.parametrize("discover,initialize,reason", [
        (None, None, "no reply to initialize within"),
        ([0, UNKNOWN], None, "no reply to initialize within"),
        (None, [0, UNKNOWN], "initialize failed.*Method not found"),
    ], ids=["silent", "loads too long", "refused"])
    async def test_otherwise_it_fails_at_the_limit_with_its_reason(
        self, monkeypatch, discover, initialize, reason
    ):
        monkeypatch.setattr(client_mod, "_PROBE_TIMEOUT", 0.2)
        monkeypatch.setattr(client_mod, "STDIO_START_TIMEOUT", 1.0)
        conn = self._server(discover, initialize)
        with pytest.raises(MCPError, match=reason):
            await conn.connect()
        assert conn._stdio is None and conn._pending == {}  # noqa: SLF001


class TestStdioProbeCasualtyRespawn:
    async def test_phase_one_reply_tasks_finish_before_shutdown(self, monkeypatch):
        """Cancel parked replies before waiting for the dead transport's shutdown."""
        conn = _stdio("legacy")

        class ParkedTransport:
            async def send(self, _message):
                await asyncio.Event().wait()

        conn._accept_server_requests = True  # noqa: SLF001
        conn._stdio = ParkedTransport()  # type: ignore[assignment]  # noqa: SLF001
        conn._on_stdio_message(  # noqa: SLF001
            {
                "jsonrpc": "2.0",
                "id": "phase-one-request",
                "method": "sampling/createMessage",
                "params": {},
            }
        )
        await asyncio.sleep(0)

        class DeadTransport:
            returncode = 3

            async def shutdown(self):
                assert conn._server_reply_tasks == set()  # noqa: SLF001

        class FreshTransport:
            async def start(self):
                return None

        monkeypatch.setattr(conn, "_new_stdio_transport", FreshTransport)

        async def fail_initialize(_deadline):
            raise MCPConnectError("unsupported")

        monkeypatch.setattr(conn, "_initialize_legacy_stdio", fail_initialize)
        with pytest.raises(MCPConnectError, match="unsupported"):
            await conn._respawn_probe_casualty_for_legacy(  # noqa: SLF001
                DeadTransport(), asyncio.get_running_loop().time() + 5  # type: ignore[arg-type]
            )

    async def test_exit_status_is_sampled_only_after_shutdown(self, monkeypatch):
        """EOF can arrive before wait() publishes the return code."""

        class DeadTransport:
            returncode = None

            async def shutdown(self):
                self.returncode = 7

        class FreshTransport:
            async def start(self):
                return None

        conn = _stdio("legacy")
        monkeypatch.setattr(conn, "_new_stdio_transport", FreshTransport)

        async def fail_initialize(_deadline):
            raise MCPConnectError("unsupported")

        monkeypatch.setattr(conn, "_initialize_legacy_stdio", fail_initialize)
        with pytest.raises(MCPConnectError, match="unsupported") as excinfo:
            await conn._respawn_probe_casualty_for_legacy(  # noqa: SLF001
                DeadTransport(), asyncio.get_running_loop().time() + 5  # type: ignore[arg-type]
            )
        assert "first process exit status 7" in str(excinfo.value)

    @pytest.mark.parametrize("control", [asyncio.CancelledError, SystemExit, KeyboardInterrupt])
    async def test_respawn_does_not_wrap_process_control_exceptions(self, monkeypatch, control):
        conn = _stdio("legacy-die-on-discover")

        async def stop_control(_deadline):
            raise control

        monkeypatch.setattr(conn, "_initialize_legacy_stdio", stop_control)
        with pytest.raises(control):
            await conn.connect()
        assert conn._stdio is None  # noqa: SLF001
