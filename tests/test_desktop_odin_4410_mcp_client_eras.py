"""Odin 4.41.0's tests/test_mcp_client_eras.py: the cases his 4.37.0 to 4.41.0 changed or added.

Desktop's fake server keeps its 4.13.0 bytes; Odin's new refusals are added around it.
"""

from __future__ import annotations

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from src.tools.mcp import client as client_mod
from src.tools.mcp import protocol as proto
from src.tools.mcp.client import MCPServerConnection
from src.tools.mcp.errors import MCPConnectError
from tests.fakes.mcp_http import make_app


async def _http_server(mode: str):
    app, state = make_app(mode)
    state["refuse"] = {}  # {method: (HTTP status, plain-text body)}, before any handler

    @web.middleware
    async def refuse(request, handler):
        method = (await request.json()).get("method") if request.can_read_body else None
        if method not in state["refuse"]:
            return await handler(request)
        state["calls"][method] = state["calls"].get(method, 0) + 1
        status, text = state["refuse"][method]
        return web.Response(status=status, text=text)

    app.middlewares.append(refuse)
    server = TestServer(app)
    await server.start_server()
    return server, str(server.make_url("/mcp")), state


class TestHttpStrictEraEvidence:
    async def _refused(self, refusals, mode="legacy-session"):
        server, url, state = await _http_server(mode)
        state["refuse"] = refusals
        return server, state, MCPServerConnection("refused", "http", url=url)

    async def test_internal_error_never_initializes(self):
        server, state, conn = await self._refused({}, "probe-200-internal")
        try:
            with pytest.raises(MCPConnectError, match="not era evidence"):
                await conn.connect()
            assert "initialize" not in state["calls"]
        finally:
            await conn.disconnect()
            await server.close()

    @pytest.mark.parametrize("status, text", [
        (404, "Invalid session ID"),  # Go mcp-go 0.44 to 0.58
        (415, "fail to deserialize request body"),  # Rust rmcp 0.x
        (422, "Unexpected message, expect initialize request"),  # Rust rmcp 1.x and 2.x
        (400, "Bad Request: Missing session ID"),
        (404, ""), (405, ""), (406, ""),
    ])
    async def test_a_server_that_refuses_the_probe_is_initialized(self, status, text):
        """#912: only 400 counted, so servers built with these libraries could not be added."""
        server, state, conn = await self._refused({"server/discover": (status, text)})
        try:
            await conn.connect()
            assert conn.era == proto.ERA_LEGACY and state["calls"]["initialize"] == 1
            assert "echo" in {tool.name for tool in (await conn.discover_tools()).tools}
        finally:
            await conn.disconnect()
            await server.close()

    @pytest.mark.parametrize("status", [401, 403, 407, 429, 500, 503])
    async def test_login_limit_and_server_errors_never_initialize(self, status):
        server, state, conn = await self._refused({"server/discover": (status, "")})
        try:
            with pytest.raises(MCPConnectError, match=f"HTTP {status} — not era evidence"):
                await conn.connect()
            assert state["calls"] == {"server/discover": 1}
        finally:
            await conn.disconnect()
            await server.close()

    async def test_a_wrong_address_still_fails_and_names_the_status(self):
        server, state, conn = await self._refused(
            {"server/discover": (404, ""), "initialize": (404, "")})
        try:
            with pytest.raises(MCPConnectError, match=r"initialize failed: HTTP 404 \(check"):
                await conn.connect()
            assert state["calls"] == {"server/discover": 1, "initialize": 1}
        finally:
            await conn.disconnect()
            await server.close()

    def test_a_modern_error_is_recognized_on_any_4xx(self):
        conn = MCPServerConnection("modern-404", "http", url="http://example.invalid/mcp")
        error = {"jsonrpc": "2.0", "id": 1, "error": {
            "code": -32022, "message": "Unsupported protocol version",
            "data": {"supported": list(proto.MODERN_VERSIONS)}}}
        outcome = client_mod.PostOutcome(
            client_mod.RESULT_HTTP_ERROR, status=404, messages=[error])
        assert conn._classify_http_probe(outcome, error) is True  # noqa: SLF001
        assert conn.era == proto.ERA_MODERN
