"""The stdio limit covers platform launch and the final handshake write too."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from src.tools.mcp import client
from src.tools.mcp.errors import MCPTimeoutError


@pytest.mark.parametrize("blocked", ["launch", "notification"])
async def test_start_limit_reaps_stalled_transport(monkeypatch, blocked):
    monkeypatch.setattr(client, "STDIO_START_TIMEOUT", 0.1)
    connection = client.MCPServerConnection("fixture", "stdio", command="unused")
    transport = AsyncMock()
    monkeypatch.setattr(connection, "_new_stdio_transport", lambda: transport)
    if blocked == "launch":
        transport.start.side_effect = asyncio.Event().wait
    else:
        async def exchange(message):
            if message["method"] == "notifications/initialized":
                await asyncio.Event().wait()
            else:
                answer = ({"error": {"code": -32601, "message": "unknown"}}
                          if message["method"] == "server/discover" else
                          {"result": {"protocolVersion": "2025-06-18", "capabilities": {}}})
                connection._on_stdio_message({"jsonrpc": "2.0", "id": message["id"], **answer})

        transport.send.side_effect = exchange
    async with asyncio.timeout(2):
        with pytest.raises(MCPTimeoutError, match="timed out"):
            await connection.connect()
    transport.shutdown.assert_awaited_once()
    assert not connection.connected and not connection._pending
