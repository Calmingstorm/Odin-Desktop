"""Exit after a package swap must leave the edited skill usable on restart."""
import asyncio
import os
import shutil
import subprocess
import sys
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import Mock

import pytest

from src.desktop.core import CoreService
from src.tools import skill_manager
from tests.test_desktop_core_lifecycle import connect, profile, receive, request, send
from tests.test_desktop_management_core import TemporaryKeyring
from tests.test_desktop_management_core import no_network as no_network
from tests.test_desktop_skills import code


@asynccontextmanager
async def running_core(paths, address, identity):
    core = CoreService(paths, address, identity, secret_backend=TemporaryKeyring())
    read_fd, write_fd = os.pipe()
    writer = None
    try:
        await core.start(read_fd)
        reader, writer, _ = await connect(address)
        yield core, reader, writer
    finally:
        if writer is not None:
            writer.close()
            await writer.wait_closed()
        await asyncio.wait_for(core.close(), 6)
        os.close(read_fd)
        os.close(write_fd)
        sys.modules.pop("skill_exit_fixture", None)


def write_package(directory, version, source):
    directory.mkdir(exist_ok=True)
    (directory / "skill_exit_fixture.py").write_text(source)
    # Replace the metadata alongside the module so discovery sees just one version.
    info = directory / "skill_exit_fixture.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: skill-exit-fixture\nVersion: {version}\n"
    )


@pytest.mark.parametrize("dynamic", [False, True], ids=["static", "additional-dependency"])
async def test_exit_during_package_cleanup(tmp_path, monkeypatch, dynamic):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setenv("PIP_NO_INDEX", "1")
    monkeypatch.setenv("PIP_CONFIG_FILE", os.devnull)
    location = profile(tmp_path)
    root = location[0].data_dir
    target = root / "skill-packages"
    package = target / "skill_exit_fixture.py"
    source = root / "skills" / "demo.py"
    # Both versions satisfy the original range, but v2 removed the old API.
    original = code(body="from skill_exit_fixture import legacy; return legacy()",
                    dependencies=["skill-exit-fixture>=1"])
    edited = code(body="from skill_exit_fixture import modern; return modern()",
                  dependencies=["skill-exit-fixture==2"])
    if dynamic:
        edited += "SKILL_DEFINITION['dependencies'].append('skill-exit-extra')\n"
    v1 = "def legacy(): return 'API v1'\n"
    v2 = "def modern(): return 'API v2'\n\n"
    cleaning, resume = threading.Event(), threading.Event()
    remove = shutil.rmtree

    def hold_cleanup(path, *args, **kwargs):
        base = Path(path)
        if (base.parent == root and base.name.startswith(".pip-")
                and (base / "old" / package.name).is_file()):
            cleaning.set()
            assert resume.wait(10)
        return remove(path, *args, **kwargs)

    async def staged(argv, timeout, env):
        assert "pip" in argv and "skill-exit-fixture==2" in argv
        write_package(Path(argv[argv.index("--target") + 1]), 2, v2)
        return subprocess.CompletedProcess(argv, 0, "", "")

    async with running_core(*location) as (core, reader, writer):
        write_package(target, 1, v1)
        monkeypatch.setattr(core._skill_installs, "_install", staged)
        initial = {"name": "demo", "code": original}
        assert (await request(reader, writer, "skills.save", initial))["ok"]
        first = await request(reader, writer, "skills.test", {"name": "demo"})
        assert first["result"]["result"] == "API v1"
        sys.modules.pop("skill_exit_fixture", None)
        monkeypatch.setattr(shutil, "rmtree", hold_cleanup)
        command_id = str(uuid.uuid4())
        await send(writer, {"t": "req", "id": command_id, "method": "skills.save",
                            "params": {"name": "demo", "code": edited}})
        closing = None
        try:
            assert await asyncio.to_thread(cleaning.wait, 5)
            assert package.read_text() == v2 and source.read_text() == original
            assert (await request(reader, writer, "runtime.shutdown", {"reason": "exit"},
                                  timeout=3))["ok"]
            closing = asyncio.create_task(core.close())
            async with asyncio.timeout(3):
                while not core.server._closing:
                    await asyncio.sleep(0.01)
            assert not closing.done() and not core.store._closed
        finally:
            resume.set()
            if closing is not None:
                await asyncio.wait_for(closing, 6)
        saved = await receive(reader)
        assert saved["id"] == command_id and saved["ok"], saved
        assert (await receive(reader))["t"] == "bye"
        assert core._close_complete and not list(root.glob(".pip-*"))
        assert source.read_text() == edited and package.read_text() == v2

    # Reopening needs no repair of the promoted package. Only a deferred
    # dynamic dependency may be retried, and the skill still works offline.
    offline = Mock(return_value=(False, "offline fixture"))
    monkeypatch.setattr(skill_manager, "_install_packages", offline)
    async with running_core(*location) as (_, reader, writer):
        after = await request(reader, writer, "skills.test", {"name": "demo"})
        assert after["result"]["result"] == "API v2", after
        if dynamic:
            offline.assert_called_once_with(["skill-exit-extra"], target=target)
        else:
            offline.assert_not_called()
