"""Private socket regressions. No desktop, bus daemon, consent or native input."""
from __future__ import annotations

import asyncio
import importlib.util
import os
import shutil
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest

SOURCE = Path(__file__).parents[1] / "src/computer/runtime/wayland_portal.py"
SPEC = importlib.util.spec_from_file_location("portal_deadlines_r8_test", SOURCE)
portal = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(portal)

# Bounds for the real helper process (a fresh interpreter that imports GI).
# HELPER_EXIT_BOUND is the property. After the helper receives open and imports
# GI, its worker caps the synchronous bus auth at 3 s, starting just before it
# connects; a helper that ignored EOF, cancellation or its deadline would
# still exit at that cap. Each test starts its clock before the helper can
# receive open (the cap cannot have started yet), so a late accept() cannot
# hide it: an exit at the cap measures at least 3 s and fails, while a prompt
# exit measures well under a second. HELPER_START_BOUND only covers waits before
# that clock starts. HELPER_SNAPSHOT_AFTER samples a stuck session helper before
# the session's own 2 s graceful wait ends in a kill. (A session that had to
# kill the helper also fails the empty cleanup_errors receipt.)
HELPER_START_BOUND = 10
HELPER_EXIT_BOUND = 2.8
HELPER_SNAPSHOT_AFTER = 1.5
# Starts the helper exactly as its own __main__ would, with all-thread Python
# stacks on SIGUSR1, so a helper that outlives HELPER_EXIT_BOUND explains why.
# Under Yama ptrace_scope=1 it also names any process as its ptracer, so the
# test's gdb (not an ancestor of the helper) may read native stacks of a stall.
HELPER_LAUNCHER = """\
import faulthandler, runpy, signal, sys
faulthandler.register(signal.SIGUSR1, all_threads=True)
try:
    import ctypes
    ctypes.CDLL(None).prctl(0x59616D61, ctypes.c_ulong(-1), 0, 0, 0)
except Exception:
    pass
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


class BudgetSocket:
    """A socket view whose every receive gets only what is left of one absolute
    deadline. A per-socket timeout renews on each read, and a framed reply takes
    several (portal._receive reads a header, then the payload; a fence event may
    come first), so a stall anywhere would otherwise be reported late."""

    def __init__(self, sock, deadline):
        self.sock, self.deadline = sock, deadline

    def _arm(self):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("helper exit budget spent")
        self.sock.settimeout(left)

    def recv(self, *args):
        self._arm()
        return self.sock.recv(*args)

    def recvmsg(self, *args):
        self._arm()
        return self.sock.recvmsg(*args)


def _mapping(pid, address):
    """Name the mapping holding an address: a library path, [stack], [heap] or anon."""
    try:
        value = int(address, 16)
        for line in Path(f"/proc/{pid}/maps").read_text(errors="replace").splitlines():
            parts = line.split(None, 5)
            low, high = (int(bound, 16) for bound in parts[0].split("-"))
            if low <= value < high:
                return parts[5] if len(parts) == 6 else "anon"
    except (OSError, ValueError, IndexError):
        pass
    return "?"


def _thread_lines(pid):
    """Cheap /proc reads only: safe on the event loop while a deadline runs."""
    lines = []
    tasks = Path(f"/proc/{pid}/task")
    try:
        for tid in sorted(os.listdir(tasks)):
            fields = []
            for name in ("comm", "wchan", "syscall"):
                try:
                    text = (tasks / tid / name).read_text(errors="replace")
                    fields.append(text.split("\n")[0][:160])
                except OSError as exc:
                    fields.append(type(exc).__name__)
            try:
                stat = (tasks / tid / "stat").read_text(errors="replace")
                state = stat.rsplit(")", 1)[1].split()[0]
            except (OSError, IndexError):
                state = "?"
            call = fields[2].split()
            # /proc syscall: number, six arguments, stack pointer, program counter.
            where = (f" | arg1 in {_mapping(pid, call[1])}, pc in {_mapping(pid, call[8])}"
                     if len(call) == 9 else "")
            lines.append(f"  thread {tid} {fields[0]!r} state {state} wchan {fields[1]} "
                         f"syscall {fields[2]}{where}")
    except OSError as exc:
        lines.append(f"  no thread states: {exc}")
    return lines


def _stacks(process, stderr_path):
    """Python stacks (SIGUSR1) and native stacks (gdb). Slow, and gdb pauses its
    target: run it only on a helper already late. Never raises: a diagnostic
    failure must not replace the error its caller is handling."""
    lines = []
    try:
        os.kill(process.pid, signal.SIGUSR1)
    except Exception as exc:
        lines.append(f"  no Python stacks: {type(exc).__name__}")
    try:
        gdb = shutil.which("gdb")
        if gdb is not None and process.poll() is None:
            native = subprocess.run(
                [gdb, "-p", str(process.pid), "-batch", "-nx", "-ex", "set pagination off",
                 "-ex", "thread apply all bt 30"],
                capture_output=True, text=True, errors="replace", timeout=30,
                stdin=subprocess.DEVNULL,
            )
            frames = [row for row in native.stdout.splitlines()
                      if row.startswith(("Thread ", "#"))]
            if frames:
                lines.append("Native stacks:\n" + "\n".join(frames)[-8000:])
            else:
                # gdb can exit 0 without attaching; keep its reason.
                lines.append(f"  no native stacks: gdb exit {native.returncode}: "
                             f"{native.stderr.strip()[-600:]}")
    except Exception as exc:
        lines.append(f"  no native stacks: {type(exc).__name__}")
    time.sleep(0.2)
    try:
        lines.append("Python stacks:\n" + Path(stderr_path).read_text(errors="replace")[-8000:])
    except Exception as exc:
        lines.append(f"  no Python stacks: {type(exc).__name__}")
    return lines


def helper_stuck_report(process, stderr_path=None):
    """Thread states (and Python and native stacks, if launched with
    HELPER_LAUNCHER) of a helper that has not finished within HELPER_EXIT_BOUND.
    The stacks are slow: call this only after a timing verdict."""
    if process is None:
        return f"helper not started within {HELPER_EXIT_BOUND} s"
    lines = [f"helper {process.pid} not finished within {HELPER_EXIT_BOUND} s"]
    lines += _thread_lines(process.pid)
    if stderr_path is not None:
        lines += _stacks(process, stderr_path)
    return "\n".join(lines)


def helper_thread_report(process):
    """The cheap part of helper_stuck_report, for snapshots taken mid-deadline."""
    if process is None:
        return f"helper not started within {HELPER_EXIT_BOUND} s"
    code = process.poll()
    if code is not None:
        return f"helper {process.pid} exited with {code}"
    return "\n".join([f"helper {process.pid} still running", *_thread_lines(process.pid)])


class HelperStacks:
    """Stacks of one late helper, read once by whichever path claims them first:
    the session's expired graceful wait, or a test failure after the deadline."""

    def __init__(self):
        self.text = ""
        self._lock = threading.Lock()
        self._started, self._done = threading.Event(), threading.Event()

    def capture(self, process, stderr_path):
        """Read the stacks of a live helper, or wait for a capture already under
        way. Never raises."""
        with self._lock:
            claimed = not self._started.is_set()
            self._started.set()
        if not claimed:
            self._done.wait(40)
            return self.text
        try:
            if process is not None and process.poll() is None:
                self.text = "\n".join(_stacks(process, stderr_path))
            elif process is not None:
                # An exited helper has no stacks to read; its stderr says why.
                tail = Path(stderr_path).read_text(errors="replace")[-8000:]
                self.text = f"Helper stderr (exit {process.returncode}):\n{tail}"
        except Exception as exc:
            self.text = f"  stack capture failed: {type(exc).__name__}"
        finally:
            self._done.set()
        return self.text

    def wait(self):
        if self._started.is_set():
            self._done.wait(40)


def launch_helpers_with_stacks(monkeypatch, stderr_path):
    """Start session-spawned helpers through HELPER_LAUNCHER with stderr kept.

    When the session's graceful wait for a helper times out, the helper is late
    by the product's own rule and is about to be killed: read its Python and
    native stacks at that moment, then let the timeout propagate. A helper that
    recovers inside the wait is never paused by a debugger."""
    real = portal.subprocess.Popen
    stacks = HelperStacks()

    class StackPopen(real):
        _helper = False

        def __init__(self, argv, **kwargs):
            if list(argv[:2]) != ["/usr/bin/python3", "-I"] or "--helper" not in argv:
                super().__init__(argv, **kwargs)
                return
            with open(stderr_path, "wb") as stderr_file:
                kwargs["stderr"] = stderr_file
                super().__init__(["/usr/bin/python3", "-I", "-c", HELPER_LAUNCHER, *argv[2:]],
                                 **kwargs)
            self._helper = True

        def wait(self, timeout=None):
            try:
                return super().wait(timeout)
            except subprocess.TimeoutExpired:
                if self._helper:
                    stacks.capture(self, stderr_path)  # never raises
                raise

    monkeypatch.setattr(portal.subprocess, "Popen", StackPopen)
    return stacks


def filled_socket():
    left, right = socket.socketpair()
    left.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
    left.setblocking(False)
    try:
        while True:
            left.send(b"x" * 4096)
    except BlockingIOError:
        pass
    left.setblocking(True)
    return left, right


@pytest.mark.parametrize("end", ["eof", "deadline"])
def test_initial_bus_auth_is_cancellable_and_helper_exits(tmp_path, end):
    check = subprocess.run(["/usr/bin/python3", "-I", "-c", "from gi.repository import Gio"],
                           capture_output=True, timeout=3)
    if check.returncode:
        pytest.skip("optional system GI unavailable")
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(str(tmp_path / "stalled-bus"))
    listener.listen(1)
    controller, child = socket.socketpair()
    process, peer = None, None
    stderr_path = tmp_path / "helper-stderr.txt"

    def reply(ident, sock=controller):
        while True:
            message, _, fd = portal._receive(sock)
            assert fd is None
            if message.get("id") == ident:
                return message

    try:
        with open(stderr_path, "wb") as stderr_file:
            process = subprocess.Popen(
                ["/usr/bin/python3", "-I", "-c", HELPER_LAUNCHER, str(SOURCE), "--helper",
                 str(child.fileno()), "unix:path=" + str(tmp_path / "stalled-bus"),
                 str(os.getuid())],
                pass_fds=(child.fileno(),), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=stderr_file)
        child.close()
        lock = threading.Lock()
        # A request with no session is refused but proves the helper's command
        # loop is running; its auth cap cannot start before the open below.
        portal._send(controller, lock, {"action": "ready-probe", "id": "ready"})
        controller.settimeout(HELPER_START_BOUND)
        assert "error" in reply("ready")
        ready = time.monotonic()

        def remaining():
            left = HELPER_EXIT_BOUND - (time.monotonic() - ready)
            if left <= 0:
                pytest.fail(helper_stuck_report(process, stderr_path))
            return left

        portal._send(controller, lock, {
            "action": "open", "id": "test", "timeout_seconds": .3 if end == "deadline" else 10})
        try:
            listener.settimeout(remaining())
            peer, _ = listener.accept()
            peer.settimeout(remaining())
            assert peer.recv(4096)
            if end == "deadline":
                assert "error" in reply("test", BudgetSocket(controller, ready + HELPER_EXIT_BOUND))
            else:
                portal._shutdown(controller)
                controller.close()
            process.wait(timeout=remaining())
        except (TimeoutError, subprocess.TimeoutExpired):
            pytest.fail(helper_stuck_report(process, stderr_path))
        assert time.monotonic() - ready < HELPER_EXIT_BOUND
        assert process.poll() is not None
        peer.settimeout(HELPER_START_BOUND)
        # AUTH may already be buffered behind the first partial read. Drain the
        # bounded handshake and require EOF, not a packet-boundary coincidence.
        trailing = b""
        while True:
            chunk = peer.recv(4096)
            if not chunk:
                break
            trailing += chunk
            assert len(trailing) <= 4096
    finally:
        portal._shutdown(controller)
        controller.close()
        child.close()
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=2)
        if peer is not None:
            peer.close()
        listener.close()


def test_open_deadline_and_cancellation_reap_auth_stalled_helper(tmp_path, monkeypatch):
    stderr_path = tmp_path / "helper-stderr.txt"
    stacks = launch_helpers_with_stacks(monkeypatch, stderr_path)

    async def run():
        listener = socket.socket(socket.AF_UNIX)
        listener.bind(str(tmp_path / "bus"))
        listener.listen(1)
        listener.setblocking(False)
        session = portal.WaylandPortalSession("unix:path=" + str(tmp_path / "bus"), os.getuid())
        task, peer, snapshot = None, None, None
        try:
            # The session spawns the helper and sends open; the auth cap starts
            # only after the helper receives it, so the clock starts first.
            started = time.monotonic()
            task = asyncio.create_task(session.open(timeout_seconds=10))
            loop = asyncio.get_running_loop()

            def remaining():
                return max(0.0, HELPER_EXIT_BOUND - (time.monotonic() - started))

            try:
                peer, _ = await asyncio.wait_for(loop.sock_accept(listener), remaining())
                assert await asyncio.wait_for(loop.sock_recv(peer, 4096), remaining())
            except TimeoutError:
                # Share the capture guard: the session's expired wait may claim it too.
                pytest.fail("\n".join(filter(None, (
                    helper_thread_report(session._process),
                    stacks.capture(session._process, stderr_path)))))
            task.cancel()
            snapshot_at = min(time.monotonic() + HELPER_SNAPSHOT_AFTER, started + HELPER_EXIT_BOUND)
            done, _ = await asyncio.wait({task}, timeout=max(0.0, snapshot_at - time.monotonic()))
            if not done:
                snapshot = helper_thread_report(session._process)
                done, _ = await asyncio.wait({task}, timeout=remaining())

            def describe():
                return "\n".join(filter(None, (snapshot, stacks.capture(session._process,
                                                                      stderr_path))))

            if not done or time.monotonic() - started >= HELPER_EXIT_BOUND:
                pytest.fail(describe())
            with pytest.raises(asyncio.CancelledError):
                await task
            assert session._process.poll() is not None
            receipt = await session.close()
            assert receipt["connection_closed"] and receipt["process_reaped"]
            assert not receipt["session_close_acknowledged"]
            # A helper the session had to kill was sampled live before the kill.
            assert receipt["cleanup_errors"] == [], describe()
            assert not session._reader_thread.is_alive()
        finally:
            if task is not None:
                task.cancel()
            await session.close()
            await asyncio.to_thread(stacks.wait)
            if peer is not None:
                peer.close()
            listener.close()
    asyncio.run(run())
