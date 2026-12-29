"""Stopping a Windows stdio server as its executable lookup completes."""
from __future__ import annotations

import asyncio
import threading

import pytest

from src.desktop.platform import windows_mcp
from src.tools.mcp.errors import MCPConnectError
from tests.windows.test_windows_mcp import jobs, transport  # noqa: F401 (jobs fixture)


async def test_shutdown_wins_before_a_resolved_server_can_spawn(
        tmp_path, monkeypatch, jobs):  # noqa: F811
    program_path = tmp_path / "server.exe"
    program_path.touch()
    server, _, closed = transport(tmp_path, str(program_path))
    loop = asyncio.get_running_loop()
    looking_up, closing = asyncio.Event(), asyncio.Event()
    resume_lookup, resume_cleanup = threading.Event(), asyncio.Event()
    find_program = windows_mcp.find_program
    cleanup = server._shutdown_inner

    def lookup(*args):
        program = find_program(*args)
        loop.call_soon_threadsafe(looking_up.set)
        assert resume_lookup.wait(10)
        return program

    async def delayed_cleanup():
        # Shutdown has been requested, but its cleanup task hasn't cancelled
        # the launch yet. Let the successful lookup reach the launcher first.
        closing.set()
        await resume_cleanup.wait()
        await cleanup()

    monkeypatch.setattr(windows_mcp, "find_program", lookup)
    monkeypatch.setattr(server, "_shutdown_inner", delayed_cleanup)
    starting = asyncio.create_task(server.start())
    stopping = None
    try:
        async with asyncio.timeout(5):
            await looking_up.wait()
            stopping = asyncio.create_task(server.shutdown())
            await closing.wait()
            resume_lookup.set()
            with pytest.raises(MCPConnectError, match="test: transport shut down"):
                await asyncio.shield(starting)
    finally:
        resume_lookup.set()
        resume_cleanup.set()
        await server.shutdown()
        if stopping is not None:
            await stopping
        await asyncio.gather(starting, return_exceptions=True)

    jobs.spawn.assert_not_called()
    assert not server.available and server.pid is None
    assert closed == ["transport shut down"]
