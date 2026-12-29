"""Odin 4.46.1 connection budgets beside Desktop's frozen MCP manager suite."""

from __future__ import annotations

import asyncio

from src.tools.mcp import client as client_mod
from src.tools.mcp import manager as manager_mod
from src.tools.mcp.manager import STATE_CONNECTED, STATE_CONNECTING, MCPManager
from tests.test_mcp_manager import FAKE, _stdio_config


class TestConnectLimits:
    """A server launched locally may still be downloading when an HTTP start would expire."""

    @staticmethod
    def _slow(seconds: float) -> dict:
        code = (f"import runpy, sys, time; time.sleep({seconds}); sys.argv = ['x', 'legacy']; "
                f"runpy.run_path({FAKE!r}, run_name='__main__')")
        return _stdio_config(args=["-c", code])

    @staticmethod
    async def _started() -> MCPManager:
        manager = MCPManager()
        await manager.load_desired_state(enabled=True, servers={})
        return manager

    async def test_a_slow_stdio_server_connects_at_the_first_attempt(self, monkeypatch):
        monkeypatch.setattr(manager_mod, "_CONNECT_BUDGET_S", 0.2)
        manager = await self._started()
        try:
            await manager.add_server("slow", self._slow(0.8))
            [server] = manager.get_status()["servers"]
            assert server["state"] == STATE_CONNECTED
            assert manager.has_tool("mcp_slow_echo")
        finally:
            await manager.shutdown()

    async def test_a_silent_http_server_still_fails_at_the_short_limit(self, monkeypatch):
        monkeypatch.setattr(manager_mod, "_CONNECT_BUDGET_S", 0.3)
        writers = []
        silent = await asyncio.start_server(
            lambda _, writer: writers.append(writer), "127.0.0.1", 0)
        port = silent.sockets[0].getsockname()[1]
        manager = await self._started()
        try:
            async with asyncio.timeout(5):
                await manager.add_server(
                    "mute", {"transport": "http", "url": f"http://127.0.0.1:{port}/mcp"})
            [server] = manager.get_status()["servers"]
            assert server["state"] != STATE_CONNECTED
            assert "connect timed out" in server["last_error"]
        finally:
            await manager.shutdown()
            silent.close()
            for writer in writers:
                writer.close()
                await writer.wait_closed()
            await silent.wait_closed()

    async def test_saving_a_slow_server_does_not_wait_until_it_is_up(self, monkeypatch):
        monkeypatch.setattr(manager_mod, "_FIRST_ATTEMPT_WAIT_S", 0.2)
        manager = await self._started()
        try:
            await manager.add_server("slow", self._slow(0.8))
            assert manager.get_status()["servers"][0]["state"] == STATE_CONNECTING
            async with asyncio.timeout(10):
                while not manager.has_tool("mcp_slow_echo"):
                    await asyncio.sleep(0.02)
        finally:
            await manager.shutdown()

    async def test_a_server_that_never_answers_says_what_was_missing(self, monkeypatch):
        monkeypatch.setattr(client_mod, "_PROBE_TIMEOUT", 0.2)
        monkeypatch.setattr(client_mod, "STDIO_START_TIMEOUT", 0.6)
        manager = await self._started()
        try:
            await manager.add_server("mute", _stdio_config("silent"))
            [server] = manager.get_status()["servers"]
            assert "no reply to initialize within 0." in server["last_error"]
        finally:
            await manager.shutdown()
        assert manager_mod._STDIO_CONNECT_BUDGET_S > 60
