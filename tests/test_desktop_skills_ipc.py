"""Real profile management, wire ordering and ownership during a package install."""
import asyncio
import os
import threading
import uuid

import pytest

from src.desktop.core import CoreService
from tests.test_desktop_core_lifecycle import connect, profile, receive, request, send
from tests.test_desktop_management_core import TemporaryKeyring
from tests.test_desktop_skills import code


@pytest.fixture
async def installing(tmp_path, monkeypatch):
    started, finish = threading.Event(), threading.Event()

    def install(*args, **kwargs):
        started.set()
        assert finish.wait(15)
        return [], [], []

    monkeypatch.setattr("src.tools.skill_manager.resolve_dependencies", install)
    paths, address, token = profile(tmp_path)
    service = CoreService(paths, address, token, secret_backend=TemporaryKeyring())
    rfd, wfd = os.pipe()
    writer = None
    try:
        await service.start(rfd)
        reader, writer, _ = await connect(address)
        prompt = service.engine.deps.prompt_builder
        assert not prompt.cached_skills_list_text()
        initial = {"name": "demo", "code": code()}
        assert (await request(reader, writer, "skills.save", initial))["ok"]
        assert "demo" in prompt.cached_skills_list_text()
        command_id = str(uuid.uuid4())
        params = {"name": "demo", "code": code(dependencies=["example"], body="return 'new'")}
        await send(writer, {"t": "req", "id": command_id, "method": "skills.save",
                            "params": params})
        assert await asyncio.to_thread(started.wait, 3)
        yield service, reader, writer, command_id, params, finish
    finally:
        finish.set()
        if writer:
            writer.close()
            await writer.wait_closed()
        await service.close()
        os.close(rfd)
        os.close(wfd)


async def test_install_does_not_queue_pages_or_a_second_save(installing):
    _, reader, writer, command_id, params, finish = installing
    async with asyncio.timeout(5):
        for method in ("status.get", "hosts.list", "settings.schema", "mcp.status"):
            assert (await request(reader, writer, method))["ok"]
        rows = (await request(reader, writer, "skills.list"))["result"]
        assert [s["name"] for s in rows] == ["demo"]
        info = (await request(reader, writer, "skills.get", {"name": "demo"}))["result"]
        assert info["code"] == code()
        assert (await request(reader, writer, "skills.save", params))["error"]["code"] == "busy"
        conflict = await request(reader, writer, "skills.list", command_id=command_id)
        assert conflict["error"]["code"] == "id_conflict"
        changed = await request(reader, writer, "mcp.set_global_enabled", {"enabled": True})
        assert changed["ok"], changed
        finish.set()
        saved = await receive(reader)
        assert saved["id"] == command_id and saved["ok"] and "settings_change" not in saved
        assert await request(reader, writer, "skills.save", params, command_id) == saved
        tested = await request(reader, writer, "skills.test", {"name": "demo"})
        assert tested["result"]["result"] == "new"


async def test_reconnect_joins_only_the_matching_save_and_receives_final_receipt(installing):
    service, _, writer, command_id, params, finish = installing
    writer.close()
    await writer.wait_closed()
    reader, replacement, _ = await connect(service.socket_path)
    try:
        await send(replacement, {"t": "req", "method": "skills.save", "params": params,
                                 "id": command_id})
        assert (await request(reader, replacement, "status.get", timeout=2))["ok"]
        finish.set()
        final = await receive(reader, timeout=3)
        assert final["id"] == command_id and final["ok"]
        conflict = await request(reader, replacement, "skills.save", {**params, "code": code()},
                                 command_id, timeout=2)
        assert conflict["error"]["code"] == "id_conflict"
        assert await request(reader, replacement, "skills.save", params, command_id) == final
    finally:
        replacement.close()
        await replacement.wait_closed()


async def test_exit_during_install_settles_before_bye(installing):
    service, reader, writer, command_id, _, finish = installing
    assert (await request(reader, writer, "runtime.shutdown", {"reason": "exit"}, timeout=2))["ok"]
    closing = asyncio.create_task(service.close())
    try:
        async with asyncio.timeout(3):
            while not service.server._closing:
                await asyncio.sleep(0.01)
        assert not closing.done() and not service.store._closed
    finally:
        finish.set()
        await asyncio.wait_for(closing, 5)
    assert (await receive(reader))["id"] == command_id
    assert (await receive(reader))["t"] == "bye"
    assert service._close_complete and not service.server._skill_saves
