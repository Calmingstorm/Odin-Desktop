"""Give Core's pip calls the same process-tree ownership as local commands."""
from __future__ import annotations

import asyncio
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import ExitStack, suppress
from pathlib import Path

from ..async_utils import to_thread_settled
from ..tools.local_supervisor import SupervisorError

# The synchronous dependency resolver is shared with standalone SkillManagers. Only
# a Core holding the profile lease owns installs into that profile's package folder.
_owners: dict[Path, SkillInstalls] = {}


class InstallCancelledError(RuntimeError):
    """Abort the save. An ordinary pip failure is only a diagnostic."""


def run_pip(target: Path | None, argv: list[str], *, timeout: int, env=None):
    owner = _owners.get(target) if target is not None else None
    if owner is None:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                              **({"env": env} if env is not None else {}))
    if threading.get_ident() == owner.thread:
        raise InstallCancelledError("Skill installation requires a worker")
    return owner.run(argv, timeout, env)


class SkillInstalls:
    """Bound to the Core loop; stop before draining workers, close before lease release."""

    def __init__(self, data_dir: Path):
        self.target = data_dir / "skill-packages"
        self.loop = asyncio.get_running_loop()
        self.thread = threading.get_ident()
        self._stopping = self.loop.create_future()
        self._writer = threading.Lock()
        self._unsettled = False
        _owners[self.target] = self

    def stop(self) -> None:
        if not self._stopping.done():
            self._stopping.set_result(None)

    async def close(self) -> None:
        self.stop()
        if self._writer.locked():
            await to_thread_settled(self._drain)
        if self._unsettled:
            raise SupervisorError("Skill installer cleanup unverified")
        if _owners.get(self.target) is self:
            del _owners[self.target]

    def _drain(self):
        with self._writer:
            pass

    def _check_open(self):
        if self._stopping.done():
            raise InstallCancelledError("Skills are shutting down")
        if self._unsettled:
            raise InstallCancelledError("Skill installer cleanup unverified")

    def run(self, argv, timeout, env):
        # Serialize only pip and promotion, in the existing dependency worker. A
        # killed pip --upgrade must never leave half a package in the import path.
        with self._writer:
            self._check_open()
            # The profile lease and writer lock exclude any live install here.
            cutoff = time.time() - 86400
            for leftover in self.target.parent.glob(".pip-*"):
                with suppress(OSError):
                    if (not leftover.is_symlink() and not leftover.is_junction()
                            and leftover.is_dir() and leftover.stat().st_mtime < cutoff):
                        shutil.rmtree(leftover)
            root = Path(tempfile.mkdtemp(dir=self.target.parent, prefix=".pip-"))
            promoted = False
            try:
                stage = root / "new"
                argv[argv.index("--target") + 1] = str(stage)
                call = self._install(argv, timeout, env)
                result = asyncio.run_coroutine_threadsafe(call, self.loop).result()
                self._check_open()
                if not result.returncode:
                    try:
                        self._promote(stage, root / "old")
                        promoted = True
                    except OSError as exc:
                        return subprocess.CompletedProcess(
                            argv, 1, stderr=("Packages were downloaded but could not replace "
                                             f"the ones in use: {exc.strerror or exc}. "
                                             "Close and restart Odin, then try again."),
                        )
                return result
            except SupervisorError:
                self._unsettled = True
                raise
            finally:
                # Keep old files for recovery if rollback itself failed.
                if not self._unsettled:
                    shutil.rmtree(root, ignore_errors=True)
                # _promote's last stop check is the rollback boundary. After it
                # returns, let the admitted save publish the matching source.
                if not promoted:
                    self._check_open()

    def _promote(self, stage: Path, backup: Path):
        # Match pip --target --upgrade: replace top-level entries, skip links,
        # and leave unrelated entries alone. Renames stay on the same volume.
        backup.mkdir()
        undo = ExitStack()
        try:
            for item in list(stage.iterdir()):
                self._check_open()
                dest = self.target / item.name
                if dest.is_symlink():
                    continue
                if dest.exists():
                    old = dest.rename(backup / item.name)
                    undo.callback(old.rename, dest)
                item.rename(dest)
                undo.callback(dest.rename, item)
            self._check_open()
        except BaseException:
            try:
                undo.close()
            except OSError as exc:
                raise SupervisorError("Skill package rollback failed") from exc
            raise

    async def _install(self, argv, timeout, env):
        # Never cancel a spawn between process creation and obtaining its owner.
        # A stop during that interval is observed immediately after launch.
        self._check_open()
        if sys.platform == "win32":
            from .platform.windows_exec import release, spawn, terminate

            job = await spawn(argv, env=env, stderr=subprocess.PIPE, kill_on_close=True)
            process = job.process
        else:
            if sys.platform == "darwin":
                from .platform.macos_jobs import create_supervised_shell
            else:
                from ..tools.local_supervisor import create_supervised_shell

            process = await create_supervised_shell(
                "exec " + shlex.join(argv), env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )

        output = asyncio.create_task(process.communicate())
        try:
            done, _ = await asyncio.wait((output, self._stopping), timeout=timeout,
                                         return_when=asyncio.FIRST_COMPLETED)
        finally:
            # Leader exit and even pipe EOF don't prove that a build hook has
            # stopped. Always settle the whole tree, including on ordinary exit.
            try:
                if sys.platform == "win32":
                    try:
                        settled = await terminate(job)
                    finally:
                        release(job)
                else:
                    settled = await process.terminate_tree(grace=0.2)
                if not settled:
                    raise SupervisorError("Skill installer cleanup unverified")
                await asyncio.wait_for(output, timeout=1)
            except Exception as exc:
                raise SupervisorError("Skill installer cleanup unverified") from exc
            finally:
                output.cancel()
                await asyncio.gather(output, return_exceptions=True)
        stdout, stderr = output.result()
        if not done:
            raise subprocess.TimeoutExpired(argv, timeout, output=stdout, stderr=stderr)
        return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
