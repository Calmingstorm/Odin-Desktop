"""Real offline pip, including its source-build children, during Core shutdown."""
import asyncio
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

from src.desktop.core import CoreService
from src.desktop.skill_install import InstallCancelledError, SkillInstalls
from src.tools.local_supervisor import SupervisorError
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


async def test_same_profile_serializes_and_shutdown_rolls_back_promotion(offline, monkeypatch):
    owner = SkillInstalls(offline)
    owner.target.mkdir()
    old = owner.target / "existing.py"
    old.write_text("old")
    entered, release = threading.Event(), threading.Event()
    calls = []

    async def staged(argv, timeout, env):
        stage = Path(argv[argv.index("--target") + 1])
        calls.append(stage)
        stage.mkdir()
        (stage / old.name).write_text("new")
        return subprocess.CompletedProcess(argv, 0)

    rename = Path.rename

    def during_rename(path, dest):
        moved = rename(path, dest)
        if path == old:
            entered.set()
            assert release.wait(5)
        return moved

    monkeypatch.setattr(owner, "_install", staged)
    monkeypatch.setattr(Path, "rename", during_rename)
    workers = []
    try:
        for name in ("first", "second"):
            workers.append(asyncio.create_task(asyncio.to_thread(
                _install_packages, [name], target=owner.target)))
            assert await asyncio.to_thread(entered.wait, 3)
        owner.stop()
    finally:
        release.set()
        results = await asyncio.gather(*workers, return_exceptions=True)
        await owner.close()
    assert len(calls) == 1 and all(isinstance(r, InstallCancelledError) for r in results)
    assert old.read_text() == "old" and not list(offline.glob(".pip-*"))


@pytest.mark.parametrize("reason", ["Permission denied", "The file is in use by another process"])
async def test_downloaded_package_rename_failure_preserves_previous_version(
    offline, monkeypatch, reason,
):
    owner = SkillInstalls(offline)
    owner.target.mkdir()
    previous = owner.target / "loaded.pyd"
    previous.write_bytes(b"old")
    rename = Path.rename

    async def staged(argv, timeout, env):
        stage = Path(argv[argv.index("--target") + 1])
        stage.mkdir()
        (stage / previous.name).write_bytes(b"new")
        return subprocess.CompletedProcess(argv, 0)

    def locked(path, dest):
        if path == previous:
            raise PermissionError(13, reason, path)
        return rename(path, dest)

    monkeypatch.setattr(owner, "_install", staged)
    monkeypatch.setattr(Path, "rename", locked)
    try:
        ok, message = await asyncio.to_thread(_install_packages, ["example"], target=owner.target)
        assert not ok and reason in message
        assert "downloaded" in message and "restart Odin" in message
        assert previous.read_bytes() == b"old" and not list(offline.glob(".pip-*"))
    finally:
        await owner.close()


async def test_installer_removes_only_old_staging_directories(offline, monkeypatch):
    owner = SkillInstalls(offline)
    stale, recent, other = [offline / name for name in (".pip-stale", ".pip-recent", "other")]
    for folder in (stale, recent, other):
        folder.mkdir()
        (folder / "keep").touch()
    old = time.time() - 90000
    for folder in (stale, other):
        os.utime(folder, (old, old))
    ordinary = offline / ".pip-file"
    ordinary.touch()
    os.utime(ordinary, (old, old))

    async def failed(argv, timeout, env):
        return subprocess.CompletedProcess(argv, 1, stderr="offline")

    monkeypatch.setattr(owner, "_install", failed)
    try:
        await asyncio.to_thread(_install_packages, ["example"], target=owner.target)
        assert not stale.exists() and ordinary.is_file()
        assert (other / "keep").exists() and (recent / "keep").exists()
    finally:
        await owner.close()


async def test_real_pip_timeout_remains_a_diagnostic(offline):
    owner = SkillInstalls(offline)
    try:
        ok, message = await asyncio.to_thread(
            _install_packages, ["example"], timeout=0, target=owner.target,
        )
        assert not ok and "timed out" in message
        assert not list(offline.glob(".pip-*"))
    finally:
        await owner.close()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux supervisor seam")
async def test_unsettled_pipe_fails_closed_instead_of_hanging(offline, monkeypatch):
    # Failed cleanup intentionally retains the profile fence.
    monkeypatch.setattr("src.desktop.skill_install._owners", {})
    owner = SkillInstalls(offline)
    started = asyncio.Event()

    class OpenPipe:
        async def communicate(self):
            started.set()
            await asyncio.Future()

        async def terminate_tree(self, grace):
            return True

    async def launch(*args, **kwargs):
        return OpenPipe()

    monkeypatch.setattr("src.tools.local_supervisor.create_supervised_shell", launch)
    worker = asyncio.create_task(asyncio.to_thread(
        _install_packages, ["example"], target=owner.target))
    async with asyncio.timeout(5):
        await started.wait()
        with pytest.raises(SupervisorError, match="cleanup unverified"):
            await owner.close()
        with pytest.raises(InstallCancelledError):
            await worker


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
        assert not list(paths.data_dir.glob(".pip-*"))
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
