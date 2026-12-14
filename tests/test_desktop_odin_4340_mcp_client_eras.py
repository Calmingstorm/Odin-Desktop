"""Era detection, negotiation, discovery, calls, and cancellation pins —
against real stdio subprocess fakes and real aiohttp Streamable HTTP fakes."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from aiohttp.test_utils import TestServer

from src.tools.mcp import client as client_mod
from src.tools.mcp.client import MCPServerConnection
from src.tools.mcp.errors import MCPConnectError
from tests.fakes.mcp_http import make_app

FAKE = str(Path(__file__).parent / "fakes" / "mcp_stdio_server.py")


def _stdio(mode: str, **kwargs) -> MCPServerConnection:
    return MCPServerConnection(
        f"fake_{mode.replace('-', '_')}",
        "stdio",
        command=sys.executable,
        args=[FAKE, mode],
        **kwargs,
    )


async def _http_server(mode: str):
    app, state = make_app(mode)
    server = TestServer(app)
    await server.start_server()
    return server, str(server.make_url("/mcp")), state


class TestStdioProbeCasualtyRespawn:
    """Die-on-unknown-method strict legacy servers (Uncraftbar's field
    report): a clean stdout EOF during the era probe — and ONLY that,
    typed, never text-matched — grants exactly one fresh-process legacy
    attempt. Era is established solely by the fresh initialize."""

    def _count_spawns(self, monkeypatch):
        instances: list = []
        real = client_mod.StdioTransport

        class CountingTransport(real):  # type: ignore[misc, valid-type]
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                instances.append(self)

        monkeypatch.setattr(client_mod, "StdioTransport", CountingTransport)
        return instances


    async def test_initialized_replacement_that_closes_is_never_published(
        self,
        monkeypatch,
        tmp_path,
    ):
        spawns = self._count_spawns(monkeypatch)
        # The replacement closes only after notifications/initialized AND this
        # fence's marker, so the closure always lands inside the publication
        # fence. The client's 50 ms fence is best effort; racing it let a late
        # close fail connect() on a later step instead, which flipped the
        # fence's lines (and the coverage gate) run to run. The patient fence
        # still returns as soon as the close fires.
        real_wait_closed = client_mod.StdioTransport.wait_closed
        marker = tmp_path / "spawn-count.fence-entered"
        fence: list[bool] = []

        async def patient_wait_closed(transport, timeout):
            marker.touch()
            closed = await real_wait_closed(transport, timeout=max(timeout, 10))
            fence.append(closed)
            return closed

        monkeypatch.setattr(client_mod.StdioTransport, "wait_closed", patient_wait_closed)
        conn = _stdio("legacy-die-after-initialize")
        conn.args.append(str(tmp_path / "spawn-count"))
        with pytest.raises(MCPConnectError) as excinfo:
            await conn.connect()
        message = str(excinfo.value)
        assert fence == [True]  # the fence ran and observed the closure
        assert len(spawns) == 2
        assert conn.connected is False
        assert "first process exit status 3" in message
        assert "fresh process exit status 8" in message
        assert all(not transport.running for transport in spawns)


