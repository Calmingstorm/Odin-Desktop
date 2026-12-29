"""Give Core's pip calls the same process-tree ownership as local commands."""
from __future__ import annotations

import asyncio
import shlex
import subprocess
import sys
import threading
from pathlib import Path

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
    return asyncio.run_coroutine_threadsafe(owner.run(argv, timeout, env), owner.loop).result()


class SkillInstalls:
    """Bound to the Core loop; stop before draining workers, close before lease release."""

    def __init__(self, data_dir: Path):
        self.target = data_dir / "skill-packages"
        self.loop = asyncio.get_running_loop()
        self.thread = threading.get_ident()
        self._stopping = self.loop.create_future()
        self._active = set()
        self._unsettled = False
        _owners[self.target] = self

    def stop(self) -> None:
        if not self._stopping.done():
            self._stopping.set_result(None)

    async def close(self) -> None:
        self.stop()
        if self._active:
            await asyncio.wait(self._active)
        if self._unsettled:
            raise SupervisorError("Skill installer cleanup unverified")
        if _owners.get(self.target) is self:
            del _owners[self.target]

    async def run(self, argv, timeout, env):
        if self._stopping.done():
            raise InstallCancelledError("Skills are shutting down")
        task = asyncio.current_task()
        self._active.add(task)
        try:
            return await self._install(argv, timeout, env)
        except SupervisorError:
            self._unsettled = True
            raise InstallCancelledError("Skill installer cleanup unverified") from None
        finally:
            self._active.remove(task)
            if self._stopping.done():
                raise InstallCancelledError("Skills are shutting down")

    async def _install(self, argv, timeout, env):
        # Never cancel a spawn between process creation and obtaining its owner.
        # A stop during that interval is observed immediately after launch.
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
            except Exception as exc:
                self._unsettled = True
                output.cancel()
                raise SupervisorError("Skill installer cleanup unverified") from exc
            finally:
                await asyncio.gather(output, return_exceptions=True)
        stdout, stderr = output.result()
        if not done:
            raise subprocess.TimeoutExpired(argv, timeout, output=stdout, stderr=stderr)
        return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
