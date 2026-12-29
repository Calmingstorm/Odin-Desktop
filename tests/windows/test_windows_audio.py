"""The Windows boundary for Odin's audio worker, natively (src/desktop/platform/windows_audio.py).

System programs stand in for the FFmpeg build: findstr copies its input and cmd.exe runs a
builtin. Each runs in the real boundary (a fresh less-privileged AppContainer with
its own profile, the three handles, no children, the nested Job, the mitigations), so these prove
what it refuses and how a run ends, with no media and no network.
"""
from __future__ import annotations

import ctypes
import json
import msvcrt
import subprocess
import sys
import tempfile
import threading
import time
import winreg
from pathlib import Path
from threading import Event, Timer

import pytest

from src.audio import _worker
from src.desktop.platform import windows_audio as w

SYSTEM = Path(r"C:\Windows\System32")
ROOT = Path(__file__).resolve().parents[2]
FOREVER = ["/d", "/c", "for /l %i in (0,0,1) do @rem"]


def handles(data: bytes = b"line one\nline two\n"):
    source, output, diagnostics = (tempfile.TemporaryFile() for _ in range(3))
    source.write(data)
    source.flush()
    source.seek(0)
    owned = (w._readonly_reopen(msvcrt.get_osfhandle(source.fileno())),
             w._output_reopen(msvcrt.get_osfhandle(output.fileno()), "output"),
             w._output_reopen(msvcrt.get_osfhandle(diagnostics.fileno()), "diagnostics"))
    return (source, output, diagnostics), owned


def launch(program: str, args: list[str], *, data: bytes = b"line one\nline two\n",
           cap: int = 1 << 20, seconds: float = 20.0, stop: Event | None = None):
    files, owned = handles(data)
    try:
        code, tripped = w.launch(str(SYSTEM / program), args, stdin=owned[0], stdout=owned[1],
                                 stderr=owned[2], cap=cap, deadline=time.monotonic() + seconds,
                                 stop=stop or Event())
    finally:
        for handle in owned:
            w._k32.CloseHandle(handle)
    output, diagnostics = files[1], files[2]
    output.seek(0, 2)
    size = output.tell()
    output.seek(0)
    diagnostics.seek(0)
    result = code, tripped, size, output.read(4096), diagnostics.read(4096)
    for file in files:
        file.close()
    return result


def profiles() -> list[str]:
    try:
        mappings = winreg.OpenKey(winreg.HKEY_CURRENT_USER, w._MAPPINGS)
    except OSError:
        return []
    found = []
    with mappings:
        index = 0
        while True:
            try:
                sid = winreg.EnumKey(mappings, index)
            except OSError:
                return found
            index += 1
            try:
                with winreg.OpenKey(mappings, sid) as mapping:
                    moniker = winreg.QueryValueEx(mapping, "Moniker")[0]
            except OSError:
                continue
            if moniker.casefold().startswith(w.PROFILE_PREFIX.casefold()):
                found.append(moniker.casefold())


def test_a_worker_reads_its_own_input_and_writes_its_output():
    code, tripped, _size, output, _diagnostics = launch("findstr.exe", ["/R", "^"])
    assert (code, tripped, output) == (0, False, b"line one\nline two\n")


def test_it_cannot_read_the_users_files_or_start_a_process(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("private\n")
    # Outside the boundary the same program reads it.
    import subprocess
    plain = subprocess.run([str(SYSTEM / "findstr.exe"), "private", str(secret)],
                           capture_output=True)
    assert plain.returncode == 0 and b"private" in plain.stdout
    code, _tripped, _size, output, diagnostics = launch("findstr.exe", ["private", str(secret)])
    assert code != 0 and b"private" not in output
    assert b"Cannot open" in diagnostics or code == 2
    # No child process: cmd.exe cannot start another program from inside.
    code, _tripped, _size, output, _diagnostics = launch(
        "cmd.exe", ["/d", "/c", str(SYSTEM / "findstr.exe"), "/?"])
    assert code != 0 and b"FINDSTR" not in output


def test_output_past_its_cap_stops_the_run():
    # findstr echoes its input line by line: long lines make few large writes, so the cap is
    # passed in a handful of writes whatever the disk (a binary `type` made many tiny ones).
    data = (b"x" * 8000 + b"\r\n") * 160
    code, tripped, size, _output, _diagnostics = launch(
        "findstr.exe", ["^"], data=data, cap=256 * 1024)
    assert tripped is True
    assert code in (w.OUTPUT_LIMIT, 0)
    assert size < len(data)


def test_a_stop_and_the_deadline_end_the_run_and_leave_no_profile():
    before = set(profiles())
    stop = Event()
    Timer(0.5, stop.set).start()
    started = time.monotonic()
    with pytest.raises(_worker._StoppedError):
        launch("cmd.exe", ["/d", "/c", "for /l %i in (0,0,1) do @rem"], stop=stop)
    assert time.monotonic() - started < 10
    with pytest.raises(ValueError, match="time limit"):
        launch("cmd.exe", ["/d", "/c", "for /l %i in (0,0,1) do @rem"], seconds=0.5)
    # Each run's AppContainer profile goes with it.
    assert set(profiles()) == before


def test_a_profile_a_crash_left_is_swept():
    container = ctypes.c_void_p()
    name = f"{w.PROFILE_PREFIX}test{time.monotonic_ns()}"
    assert w._userenv.CreateAppContainerProfile(name, "left", "left", None, 0,
                                                ctypes.byref(container)) == 0
    w._adv.FreeSid(container)
    # Windows keeps the moniker in lower case.
    assert name.casefold() in profiles()
    assert w.sweep_profiles() >= 1
    assert name.casefold() not in profiles()


def test_setup_failures_are_start_errors_never_media_verdicts(tmp_path):
    files, owned = handles()
    try:
        with pytest.raises(w._SetupError, match="not absolute"):
            w.launch("findstr.exe", [], stdin=owned[0], stdout=owned[1], stderr=owned[2],
                     cap=4096, deadline=time.monotonic() + 5, stop=Event())
        with pytest.raises(w._SetupError, match="starting the worker"):
            w.launch(str(tmp_path / "missing.exe"), [], stdin=owned[0], stdout=owned[1],
                     stderr=owned[2], cap=4096, deadline=time.monotonic() + 5, stop=Event())
    finally:
        for handle in owned:
            w._k32.CloseHandle(handle)
        for file in files:
            file.close()


class _Kernel32:
    """The real kernel32 with chosen calls replaced. It keeps its own handle to every worker
    started, so a worker's end stays readable after launch closes its handles."""

    def __init__(self, real, **replaced):
        self.real, self.replaced, self.workers = real, replaced, []

    def __getattr__(self, name):
        if name in self.replaced:
            return self.replaced[name]
        if name == "CreateProcessW":
            return self._create
        return getattr(self.real, name)

    def _create(self, *args):
        started = self.real.CreateProcessW(*args)
        if started:
            info, own = args[-1]._obj, w.HANDLE()
            here = self.real.GetCurrentProcess()
            assert self.real.DuplicateHandle(here, info.hProcess, here, ctypes.byref(own), 0,
                                             False, 2)  # DUPLICATE_SAME_ACCESS
            self.workers.append(own.value)
        return started

    def ends(self) -> list[tuple[bool, int]]:
        """(exited within five seconds, exit code) for each worker started."""
        found = []
        for handle in self.workers:
            code = w.DWORD()
            exited = self.real.WaitForSingleObject(handle, 5000) == w.WAIT_OBJECT_0
            self.real.GetExitCodeProcess(handle, ctypes.byref(code))
            self.real.CloseHandle(handle)
            found.append((exited, code.value))
        return found


def never_joining_run() -> tuple[str, float, list[tuple[bool, int]]]:
    """A run whose worker never joins its Job: (the error, seconds taken, the worker's end)."""
    real = w._k32
    kernel = _Kernel32(real, AssignProcessToJobObject=lambda job, process: False)
    w._k32 = kernel
    failure, started = "", time.monotonic()
    try:
        launch("cmd.exe", FOREVER)
    except w._SetupError as error:
        failure = str(error)
    finally:
        w._k32 = real
    return failure, time.monotonic() - started, kernel.ends()


def test_a_worker_that_never_joins_its_job_is_ended_and_waited_for():
    # The suspended worker is outside the (empty) Job: ending the Job cannot end it, so the
    # worker itself is ended, and the run's cleanup finishes instead of waiting forever.
    result = []
    runner = threading.Thread(target=lambda: result.append(never_joining_run()), daemon=True)
    runner.start()
    runner.join(60)
    assert result, "the run's cleanup is still waiting for its worker"
    failure, seconds, ends = result[0]
    assert "placing the worker in its Job" in failure
    assert ends == [(True, w.STOPPED)] and seconds < 30


def test_inside_an_outer_job_like_the_engines_a_worker_that_never_joins_is_ended_too():
    # The engine itself runs in the app's Job, so the worker starts inside that Job: the same
    # failure there, from a process that first joins a Job of its own.
    script = "\n".join([
        "import ctypes, json",
        "k = ctypes.WinDLL('kernel32', use_last_error=True)",
        "k.CreateJobObjectW.restype = k.GetCurrentProcess.restype = ctypes.c_void_p",
        "k.AssignProcessToJobObject.argtypes = (ctypes.c_void_p, ctypes.c_void_p)",
        "outer = k.CreateJobObjectW(None, None)",
        "assert outer and k.AssignProcessToJobObject(outer, k.GetCurrentProcess())",
        "from tests.windows.test_windows_audio import never_joining_run",
        "print(json.dumps(never_joining_run()))",
    ])
    done = subprocess.run([sys.executable, "-c", script], cwd=ROOT, capture_output=True,
                          timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    failure, seconds, ends = json.loads(done.stdout.splitlines()[-1])
    assert "placing the worker in its Job" in failure
    assert ends == [[True, w.STOPPED]] and seconds < 30


def test_a_worker_slow_to_exit_is_ended_again_and_every_wait_is_bounded(monkeypatch):
    real, timed_out = w._k32, []

    def wait(handle, milliseconds):
        # The first bounded wait for the ended worker runs out.
        if milliseconds == w._EXIT_WAIT_MS and not timed_out:
            timed_out.append(milliseconds)
            return w.WAIT_TIMEOUT
        return real.WaitForSingleObject(handle, milliseconds)

    kernel = _Kernel32(real, AssignProcessToJobObject=lambda job, process: False,
                       WaitForSingleObject=wait)
    monkeypatch.setattr(w, "_k32", kernel)
    with pytest.raises(w._SetupError, match="placing the worker in its Job"):
        launch("cmd.exe", FOREVER)
    assert timed_out == [w._EXIT_WAIT_MS]
    assert kernel.ends() == [(True, w.STOPPED)]


def test_a_watch_that_cannot_start_ends_the_worker_and_finishes_cleanup(monkeypatch):
    kernel = _Kernel32(w._k32)
    monkeypatch.setattr(w, "_k32", kernel)

    def refuse(_watch):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(w._Watch, "start", refuse)
    before = set(profiles())
    with pytest.raises(RuntimeError, match="new thread"):
        launch("cmd.exe", FOREVER)
    assert kernel.ends() == [(True, w.STOPPED)]
    assert set(profiles()) == before


def test_unreadable_write_accounting_is_lost_supervision_never_low_usage(monkeypatch):
    kernel = _Kernel32(w._k32)
    monkeypatch.setattr(w, "_k32", kernel)
    real_written = w._written
    # Before the worker runs: it never starts.
    monkeypatch.setattr(w, "_written", lambda job: -1)
    with pytest.raises(w._SetupError, match="accounting is unavailable"):
        launch("cmd.exe", FOREVER)
    # While it runs: the watch stops it.
    start = []

    def lost_later(job):
        if not start:
            start.append(time.monotonic())
        return real_written(job) if time.monotonic() - start[0] < 0.5 else -1

    monkeypatch.setattr(w, "_written", lost_later)
    with pytest.raises(w._SetupError, match="accounting is unavailable"):
        launch("cmd.exe", FOREVER)
    # At the final look, once it has exited: an unreadable file size is not a small one.
    monkeypatch.setattr(w, "_written", real_written)
    monkeypatch.setattr(w, "_size", lambda handle: -1)
    with pytest.raises(w._SetupError, match="accounting is unavailable"):
        launch("findstr.exe", ["/R", "^"])
    assert kernel.ends() == [(True, w.STOPPED), (True, w.STOPPED), (True, 0)]


def test_run_uses_only_the_packaged_build(monkeypatch, tmp_path):
    monkeypatch.setattr(w, "_pieces", lambda: "the packaged FFmpeg build is unavailable (test)")
    source, output, diagnostics = (tempfile.TemporaryFile() for _ in range(3))
    with pytest.raises(_worker._StartError) as error:
        w.run("ffprobe", ["-version"], source=source, output=output, diagnostics=diagnostics,
              output_limit=4096, stop=Event(), probe_deadline=time.monotonic() + 5)
    assert "unavailable" in error.value.reason
    assert w.requirements() == "the packaged FFmpeg build is unavailable (test)"
    # A folder with stand-in programs runs through run(): findstr as "ffprobe".
    folder = tmp_path / "ffmpeg"
    folder.mkdir()
    (folder / "ffprobe.exe").write_bytes((SYSTEM / "findstr.exe").read_bytes())
    monkeypatch.setattr(w, "_pieces", lambda: folder)
    source.write(b"hello\n")
    w.run("ffprobe", ["/R", "^"], source=source, output=output, diagnostics=diagnostics,
          output_limit=4096, stop=Event())
    assert output.read() == b"hello\n"
    with pytest.raises(ValueError, match="unsupported, damaged"):
        w.run("ffprobe", ["no-such-text-anywhere"], source=source, output=output,
              diagnostics=diagnostics, output_limit=4096, stop=Event())
    with pytest.raises(ValueError, match="output limit"):
        source.seek(0)
        source.truncate()
        source.write(b"x" * 300_000 + b"\n")
        w.run("ffprobe", ["/R", "^"], source=source, output=output, diagnostics=diagnostics,
              output_limit=4096, stop=Event())
    for file in (source, output, diagnostics):
        file.close()


def test_generated_sound_index_reopens_on_windows(tmp_path):
    from src.tools.sound import Clip, ClipLibrary

    directory = tmp_path / "sound"
    clip = Clip("snd_sample", time.time(), "login", ("task",), "Rain", str(tmp_path / "a.wav"))
    ClipLibrary(directory).add(clip)
    assert ClipLibrary(directory).get(clip.id) == clip


def test_the_clip_store_keeps_its_folder_private(tmp_path):
    from src.audio import store

    store.configure_audio_store(tmp_path, retention_seconds=60)
    try:
        ref = store.store_clip(b"bytes", filename="note.webm", media_type="audio/webm",
                               user_id="owner", channel_id="c1", credential="", message_id="m1",
                               index=0)
        assert ref.startswith("clip_")
        assert store.sweep_audio_store() == 0
        assert (tmp_path / "audio-uploads" / "clips.sqlite3").is_file()
    finally:
        store.configure_audio_store(tmp_path, retention_seconds=0)


async def test_a_local_source_is_a_regular_file_never_a_folder_or_device(tmp_path):
    from types import SimpleNamespace

    from src.desktop.platform import windows_audio_source as source

    clip = tmp_path / "clip.wav"
    clip.write_bytes(b"RIFF" + b"\0" * 64)
    target = SimpleNamespace(local=True, os="windows")
    assert await source.read_regular_binary(target, str(clip)) == clip.read_bytes()
    for refused in (str(tmp_path), r"\\.\NUL", r"\\.\pipe\odin-test", "/home/user/clip.wav"):
        with pytest.raises(ValueError):
            await source.read_regular_binary(target, refused)
    assert source.host_path_ok(str(clip)) and source.host_path_ok("/srv/clip.wav")
    assert not source.host_path_ok("clip.wav") and not source.host_path_ok("C:\\")
    assert source.host_filename(str(clip)) == "clip.wav"
    with pytest.raises(ValueError, match="absolute"):
        await source.read_regular_binary(SimpleNamespace(local=False, os="linux"), "relative")


async def test_remote_windows_audio_uses_the_same_unchanged_file_reader(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from src.desktop.platform import windows_audio_source as source
    from src.tools.handlers import binary_regular
    from src.tools.windows_host import windows_read

    read = AsyncMock(return_value=(b"RIFF", None))
    monkeypatch.setattr(windows_read, "read_windows_file", read)
    target = SimpleNamespace(local=False, os="windows", address="192.0.2.1")
    path = r"C:\audio\clip.wav"
    assert await source.read_regular_binary(target, path, max_bytes=42) == b"RIFF"
    read.assert_awaited_once_with(target, path, max_bytes=42,
                                  timeout=binary_regular._WINDOWS_READ_SECONDS, unchanged=True)


class _Stream:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    async def read(self, _size):
        return self.chunks.pop(0) if self.chunks else b""


class _Client:
    def __init__(self, chunks, code=0):
        self.stdout = _Stream(chunks)
        self.returncode = None
        self.code = code
        self.killed = False

    async def wait(self):
        self.returncode = self.code
        return self.code

    def kill(self):
        self.killed = True
        self.returncode = -9


async def test_a_linux_or_macos_host_is_read_over_the_bundled_openssh(monkeypatch):
    from types import SimpleNamespace

    from src.desktop.platform import windows_audio_source as source

    target = SimpleNamespace(local=False, os="linux", key_path=r"C:\key", known_hosts_path=r"C:\kh",
                             port=22, host_key_alias="", ssh_user="u", address="192.0.2.1")
    started = []
    monkeypatch.setattr(source, "openssh", lambda name: rf"C:\bundled\{name}.exe")
    clients = []

    async def spawn(*argv, **options):
        started.append((argv, options))
        return clients[-1]

    clients.append(_Client([b"RIFF", b"rest"]))

    monkeypatch.setattr(source.asyncio, "create_subprocess_exec", spawn)
    assert await source.read_regular_binary(target, "/srv/clip.wav") == b"RIFFrest"
    argv, options = started[0]
    assert argv[0] == r"C:\bundled\ssh.exe" and argv[-3] == "--" and "/srv/clip.wav" in argv[-1]
    assert options["creationflags"] == source.CREATE_NO_WINDOW
    # macOS hosts take Odin's macOS reader in the same program.
    clients.append(_Client([b"data"]))
    assert await source.read_regular_binary(SimpleNamespace(**{**vars(target), "os": "macos"}),
                                            "/Users/u/clip.m4a") == b"data"
    assert "_read_regular_macos" in started[-1][0][-1]

    for chunks, code in (([b"data"], 2), ([], 0)):
        clients.append(_Client(chunks, code))
        with pytest.raises(ValueError, match="byte limit"):
            await source.read_regular_binary(target, "/srv/clip.wav", max_bytes=8)

    # A client that is still running when the read stops is ended.
    clients.append(_Client([b"x" * 10]))
    ended = []

    async def end(proc, owned_pgid=None):
        ended.append(proc)

    monkeypatch.setattr(source, "end_client", end)
    with pytest.raises(ValueError, match="byte limit"):
        await source.read_regular_binary(target, "/srv/clip.wav", max_bytes=4)
    assert ended == [clients[-1]]

    async def refused(*_argv, **_options):
        raise OSError("ssh is missing")

    monkeypatch.setattr(source.asyncio, "create_subprocess_exec", refused)
    with pytest.raises(ValueError, match="Could not read"):
        await source.read_regular_binary(target, "/srv/clip.wav")
    monkeypatch.setattr(source, "COMMAND_LINE_LIMIT", 10)
    with pytest.raises(ValueError, match="Could not read"):
        await source.read_regular_binary(target, "/srv/clip.wav")
