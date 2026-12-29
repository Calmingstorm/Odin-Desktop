"""Skill reads on Desktop and remote hosts, and profile-scoped skill grants."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch

import pytest

from src.config.schema import ToolHost, ToolsConfig
from src.tools.hosts import HostRegistry
from src.tools.skill_context import SkillContext
from tests.desktop_adapters.tools_cases import ToolExecutor, owner_fixture, owner_id


@pytest.mark.parametrize(
    "platform, address, declared_os, windows",
    [
        ("win32", "127.0.0.1", "linux", True),
        ("win32", "::1", "windows", True),
        ("linux", "localhost", "windows", False),
        ("darwin", "127.0.0.1", "macos", False),
        ("linux", "192.0.2.1", "windows", True),
        ("win32", "192.0.2.1", "linux", False),
        ("win32", "192.0.2.1", "macos", False),
    ],
)
async def test_both_skill_reads_use_the_destination_os(
    tmp_path, platform, address, declared_os, windows
):
    registry = HostRegistry(
        {"work": ToolHost(address=address, os=declared_os)}, trust_dir=tmp_path / "trust"
    )
    execute = AsyncMock(return_value="tool output")
    context = SkillContext(
        SimpleNamespace(host_registry=registry, execute=execute), "testskill", requester_id="owner"
    )
    # Simulate only the skill's platform, not the test process or its transports.
    with patch("src.tools.skill_context.sys", SimpleNamespace(platform=platform)):
        if windows:
            denied = (r"C:\app\CONFIG.YML::$DATA", r"C:\app\CONFIG~1.YAM")
            allowed = r"C:\app\notes.txt"
        else:
            denied = ("/app/config.yml",)
            allowed = "/app/CONFIG.YML"
        for path in denied:
            assert "Access denied" in await context.read_file("work", path)
            assert "Access denied" in await context.execute_tool(
                "read_file", {"host": "work", "path": path}
            )
        execute.assert_not_awaited()
        args = {"host": "work", "path": allowed}
        assert await context.read_file("work", allowed) == "tool output"
        assert await context.execute_tool("read_file", args) == "tool output"
        assert execute.await_args_list == [
            call("read_file", dict(args, lines=200, start_line=1, raw=False), user_id="owner"),
            call("read_file", args, user_id="owner"),
        ]


async def test_read_file_requires_explicit_host_even_with_windows_default(tmp_path):
    with owner_fixture(tmp_path):
        hosts = {"pc": ToolHost(address="192.0.2.1", os="windows")}
        executor = ToolExecutor(config=ToolsConfig(hosts=hosts, default_host="pc"))
        executor._run_on_host = AsyncMock()
        context = SkillContext(executor, "testskill", requester_id=owner_id())
        assert executor._resolve_default_host(owner_id()) == "pc"
        path = "//share/app/CONFIG.YML"
        for host in ({}, {"host": None}, {"host": ""}):
            result = await context.execute_tool("read_file", {**host, "path": path})
            assert "'host' is required for read_file" in result
        assert "Access denied" in await context.execute_tool(
            "read_file", {"host": "pc", "path": path}
        )
        executor._run_on_host.assert_not_awaited()


class TestMemoryConfig:
    def test_config_and_hosts(self, tmp_path):
        with owner_fixture(tmp_path):
            hosts = {
                "srv": ToolHost(address="127.0.0.1"),
                "disabled": ToolHost(address="192.0.2.2", enabled=False),
            }
            executor = ToolExecutor(config=ToolsConfig(hosts=hosts))
            context = SkillContext(
                executor, "testskill", requester_id=owner_id(), skill_config={"a": 1}
            )
            assert context.get_config("a") == 1 and context.get_config("z", "def") == "def"
            assert context.get_all_config() == {"a": 1}
            assert context.get_hosts() == ["srv"] and context.get_services() == []
            assert SkillContext(executor, "testskill").get_hosts() == []


async def test_skill_allowed_urls_are_scoped_to_the_context():
    url = "https://api.example.com"
    allowed = SkillContext(SimpleNamespace(), "testskill", allowed_urls=(url + "/",))
    other = SkillContext(SimpleNamespace(), "testskill")
    with patch("src.tools.skill_context.is_url_blocked", return_value=True) as check:
        await allowed.http_get(url)
        check.assert_called_once_with(url, (url,))
        await other.http_post(url, json={})
        check.assert_called_with(url, ())
