"""Odin 4.46.1: the process transport keeps the target and requests a framed reply."""
from unittest.mock import AsyncMock

from src.config.schema import ToolHost, ToolsConfig
from tests.desktop_adapters.tools_cases import ToolExecutor, owner_fixture


async def test_remote_transport_uses_exact_target_without_reresolving_alias(tmp_path):
    with owner_fixture(tmp_path / "owner"):
        ex = ToolExecutor(config=ToolsConfig(hosts={"testhost": ToolHost(address="192.0.2.1")}))
        target = ex.host_registry.get("testhost")
        ex._exec_command = AsyncMock(return_value=(0, "fixture"))
        assert await ex._exec_remote_target(target, "read-fixed-evidence", 30) == (0, "fixture")
        ex._exec_command.assert_awaited_once_with(
            target.address, "read-fixed-evidence", target.ssh_user, timeout=30, target=target,
            machine_reply=True,
        )
        assert ex._exec_command.await_args.kwargs["target"] is target
