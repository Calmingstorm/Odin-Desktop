"""Real offline pip, including its source-build children, during Core shutdown."""
import asyncio
import os
import sys
import uuid

import pytest

from src.desktop.core import CoreService
from src.desktop.skill_install import InstallCancelledError, SkillInstalls
from src.tools.skill_manager import _install_packages
from tests import test_desktop_skills as fixtures
from tests.test_desktop_core_lifecycle import connect, profile, receive, request, send
from tests.test_desktop_management_core import TemporaryKeyring


@pytest.fixture
def offline(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setenv("PIP_CONFIG_FILE", os.devnull)
    monkeypatch.setenv("PIP_NO_INDEX", "1")
    monkeypatch.setenv("PIP_NO_CACHE_DIR", "1")
    monkeypatch.setenv("PIP_FIND_LINKS", str(tmp_path))
    return tmp_path


async def test_owner_is_profile_scoped_and_stopped_install_aborts(offline):
    fixtures.demo_wheel(offline)
    first = SkillInstalls(offline / "one")
    second = SkillInstalls(offline / "other 'profile'")
    specs = ["odin-demo-pkg==1.0"]
    try:
        first.stop()
        with pytest.raises(InstallCancelledError):
            await asyncio.to_thread(_install_packages, specs, target=first.target)
        assert not (first.target / "odin_demo_pkg").exists()
        ok, message = await asyncio.to_thread(_install_packages, specs, target=second.target)
        assert ok, message
        assert (second.target / "odin_demo_pkg" / "__init__.py").is_file()
        ok, message = await asyncio.to_thread(
            _install_packages, ["odin-no-such-wheel"], target=second.target,
        )
        assert not ok and "odin-no-such-wheel" in message
    finally:
        await first.close()
        await second.close()


@pytest.mark.skipif(sys.platform != "linux", reason="Unix IPC and /proc process evidence")
async def test_core_quit_reaps_pip_and_stubborn_build_descendants(offline, monkeypatch):
    # The hook and its own child ignore TERM. The latter even starts a new session,
    # so killing pip's process group alone would leave an active writer behind.
    record = offline / "pids"
    monkeypatch.setenv("ODIN_PROBE_HOOK_RECORD", str(record))
    monkeypatch.setattr(fixtures, "BACKEND", '''
import os, signal, subprocess, sys, time

def get_requires_for_build_wheel(config_settings=None):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                             start_new_session=True, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    with open(os.environ["ODIN_PROBE_HOOK_RECORD"], "w") as stream:
        print(os.getppid(), os.getpid(), child.pid, file=stream)
    time.sleep(30)
    return []
''')
    fixtures.probe_sdist(offline)
    paths, address, credential = profile(offline)
    core = CoreService(paths, address, credential, secret_backend=TemporaryKeyring())
    read_fd, write_fd = os.pipe()
    writer = None
    try:
        await core.start(read_fd)
        reader, writer, _ = await connect(address)
        original = {"name": "demo", "code": fixtures.code()}
        assert (await request(reader, writer, "skills.save", original))["ok"]
        command_id = str(uuid.uuid4())
        edited = fixtures.code(dependencies=["odin-sdist-probe==1.0"])
        await send(writer, {"t": "req", "id": command_id, "method": "skills.save",
                            "params": {"name": "demo", "code": edited}})
        async with asyncio.timeout(10):
            while not record.exists() or not record.stat().st_size:
                await asyncio.sleep(0.02)
        pids = record.read_text().split()
        assert len(pids) == 3 and all(os.path.exists(f"/proc/{pid}") for pid in pids)
        assert (await request(reader, writer, "runtime.shutdown", {"reason": "exit"},
                              timeout=2))["ok"]
        await asyncio.wait_for(core.close(), 5)
        assert core._close_complete
        assert not any(os.path.exists(f"/proc/{pid}") for pid in pids)
        receipt = await receive(reader)
        assert receipt["id"] == command_id and not receipt["ok"]
        assert (paths.data_dir / "skills" / "demo.py").read_text() == original["code"]
    finally:
        if writer is not None:
            writer.close()
            await writer.wait_closed()
        await core.close()
        os.close(read_fd)
        os.close(write_fd)
