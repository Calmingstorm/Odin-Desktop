"""Windows boundary for Odin's audio worker: a less-privileged AppContainer in a nested Job.

Odin runs FFmpeg and ffprobe under bubblewrap with prlimit (``src/audio/_worker.py``). On
Windows each run is a fresh process of the packaged FFmpeg build with:
  - its own AppContainer for that one run (less privileged: no "all application packages"
    access, no capabilities), so it can open no file, socket or object of the user's and cannot
    reach another run's process. Windows requires a registered profile for an AppContainer; each
    run's profile is created for it and deleted after it, so no state outlives the run, and a
    profile left by a crash is removed when the boundary is next checked;
  - exactly three handles: a fresh read-only open of the input (``ReOpenFile``, its own file
    position), the output file and the diagnostics file;
  - no child processes, and a nested Job (inside Desktop's own engine Job, so no UI limits) that
    caps committed memory, CPU time and the process count, and kills the worker when its handle
    closes, so a crashed engine leaves no worker behind;
  - Odin's wall deadline, and a watchdog on the output files and the Job's write counter, since
    Windows has no per-file size limit: a run that writes past the cap is stopped and refused.

Only the packaged app's own FFmpeg build runs; there is no fallback, and any setup failure
turns audio off until the probe passes again.
"""
from __future__ import annotations

import ctypes
import msvcrt
import os
import secrets
import subprocess
import threading
import time
import winreg
from ctypes import wintypes
from pathlib import Path
from threading import Event
from time import monotonic
from typing import BinaryIO

from ...audio._worker import (
    _ADDRESS_BYTES,
    _CPU_SECONDS,
    _DIAGNOSTIC_BYTES,
    _WALL_SECONDS,
    _start_error,
    _StoppedError,
)

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_adv = ctypes.WinDLL("advapi32", use_last_error=True)
_userenv = ctypes.WinDLL("userenv", use_last_error=True)

HANDLE, DWORD, BOOL = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL
_SIZE_T = ctypes.c_size_t

EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_SUSPENDED = 0x00000004
# No console at all: a console would need a console host, a child process the worker may not have.
DETACHED_PROCESS = 0x00000008
CREATE_UNICODE_ENVIRONMENT = 0x00000400
STARTF_USESTDHANDLES = 0x00000100
PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
PROC_THREAD_ATTRIBUTE_MITIGATION_POLICY = 0x00020007
PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
PROC_THREAD_ATTRIBUTE_CHILD_PROCESS_POLICY = 0x0002000E
PROC_THREAD_ATTRIBUTE_ALL_APPLICATION_PACKAGES_POLICY = 0x0002000F
PROCESS_CREATION_CHILD_PROCESS_RESTRICTED = 0x01
PROCESS_CREATION_ALL_APPLICATION_PACKAGES_OPT_OUT = 0x01
# Process creation mitigations, all "always on": no Win32k system calls (the FFmpeg build loads no
# GUI library), no extension points, no dynamic code, no images from remote or low-integrity files,
# strict handle checks, no font loading, heap termination.
MITIGATIONS = ((1 << 12) | (1 << 24) | (1 << 28) | (1 << 32) | (1 << 36) | (1 << 48) | (1 << 52)
               | (1 << 56))
GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
FILE_FLAG_WRITE_THROUGH = 0x80000000
FILE_SHARE_ALL = 0x7
HANDLE_FLAG_INHERIT = 0x1
WAIT_OBJECT_0, WAIT_TIMEOUT, INFINITE = 0, 0x102, 0xFFFFFFFF
JOB_EXTENDED_LIMITS, JOB_BASIC_AND_IO_ACCOUNTING = 9, 8
JOB_OBJECT_LIMIT_PROCESS_TIME = 0x00000002
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x00000400
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
LIMIT_FLAGS = (JOB_OBJECT_LIMIT_PROCESS_TIME | JOB_OBJECT_LIMIT_ACTIVE_PROCESS
               | JOB_OBJECT_LIMIT_PROCESS_MEMORY | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
               | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
# Exit codes this boundary gives the worker when it stops it.
STOPPED, OUTPUT_LIMIT = 0xC0DE0001, 0xC0DE0002
# The loader could not bring the worker up inside the boundary: setup, not the media.
LOADER_FAILURES = {0xC0000135, 0xC0000142, 0xC0000022, 0xC000007B, 0xC0000139}
WATCH_SECONDS = 0.001
# How long cleanup waits for an ended worker to exit, twice at most.
_EXIT_WAIT_MS = 10_000
PROFILE_PREFIX = "OdinDesktop.Media."
_MAPPINGS = (r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion"
             r"\AppContainer\Mappings")


class STARTUPINFOW(ctypes.Structure):  # noqa: N801 - the Windows API's own name
    _fields_ = [("cb", DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                ("lpTitle", wintypes.LPWSTR), ("dwX", DWORD), ("dwY", DWORD),
                ("dwXSize", DWORD), ("dwYSize", DWORD), ("dwXCountChars", DWORD),
                ("dwYCountChars", DWORD), ("dwFillAttribute", DWORD), ("dwFlags", DWORD),
                ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
                ("lpReserved2", ctypes.c_void_p), ("hStdInput", HANDLE),
                ("hStdOutput", HANDLE), ("hStdError", HANDLE)]


class STARTUPINFOEXW(ctypes.Structure):  # noqa: N801 - the Windows API's own name
    _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]


class PROCESS_INFORMATION(ctypes.Structure):  # noqa: N801 - the Windows API's own name
    _fields_ = [("hProcess", HANDLE), ("hThread", HANDLE), ("dwProcessId", DWORD),
                ("dwThreadId", DWORD)]


class SECURITY_CAPABILITIES(ctypes.Structure):  # noqa: N801 - the Windows API's own name
    _fields_ = [("AppContainerSid", ctypes.c_void_p), ("Capabilities", ctypes.c_void_p),
                ("CapabilityCount", DWORD), ("Reserved", DWORD)]


class IO_COUNTERS(ctypes.Structure):  # noqa: N801 - the Windows API's own name
    _fields_ = [(name, ctypes.c_ulonglong) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):  # noqa: N801 - the Windows API's own name
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong), ("LimitFlags", DWORD),
                ("MinimumWorkingSetSize", _SIZE_T), ("MaximumWorkingSetSize", _SIZE_T),
                ("ActiveProcessLimit", DWORD), ("Affinity", ctypes.c_size_t),
                ("PriorityClass", DWORD), ("SchedulingClass", DWORD)]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):  # noqa: N801 - the Windows API's own name
    _fields_ = [("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS), ("ProcessMemoryLimit", _SIZE_T),
                ("JobMemoryLimit", _SIZE_T), ("PeakProcessMemoryUsed", _SIZE_T),
                ("PeakJobMemoryUsed", _SIZE_T)]


class JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):  # noqa: N801 - the Windows API's own name
    _fields_ = [("TotalUserTime", ctypes.c_longlong), ("TotalKernelTime", ctypes.c_longlong),
                ("ThisPeriodTotalUserTime", ctypes.c_longlong),
                ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
                ("TotalPageFaultCount", DWORD), ("TotalProcesses", DWORD),
                ("ActiveProcesses", DWORD), ("TotalTerminatedProcesses", DWORD)]


class JOBOBJECT_BASIC_AND_IO_ACCOUNTING_INFORMATION(ctypes.Structure):  # noqa: N801 - the Windows API's own name
    _fields_ = [("BasicInfo", JOBOBJECT_BASIC_ACCOUNTING_INFORMATION), ("IoInfo", IO_COUNTERS)]


def _signatures() -> None:
    k, a, u = _k32, _adv, _userenv
    k.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p,
                                 ctypes.c_void_p, BOOL, DWORD, ctypes.c_void_p,
                                 wintypes.LPCWSTR, ctypes.POINTER(STARTUPINFOEXW),
                                 ctypes.POINTER(PROCESS_INFORMATION)]
    k.CreateProcessW.restype = BOOL
    k.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p, DWORD, DWORD,
                                                    ctypes.POINTER(_SIZE_T)]
    k.InitializeProcThreadAttributeList.restype = BOOL
    k.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, DWORD, ctypes.c_size_t,
                                            ctypes.c_void_p, _SIZE_T, ctypes.c_void_p,
                                            ctypes.c_void_p]
    k.UpdateProcThreadAttribute.restype = BOOL
    k.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    k.DeleteProcThreadAttributeList.restype = None
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k.CreateJobObjectW.restype = HANDLE
    k.SetInformationJobObject.argtypes = [HANDLE, ctypes.c_int, ctypes.c_void_p, DWORD]
    k.SetInformationJobObject.restype = BOOL
    k.QueryInformationJobObject.argtypes = [HANDLE, ctypes.c_int, ctypes.c_void_p, DWORD,
                                            ctypes.c_void_p]
    k.QueryInformationJobObject.restype = BOOL
    k.AssignProcessToJobObject.argtypes = [HANDLE, HANDLE]
    k.AssignProcessToJobObject.restype = BOOL
    k.IsProcessInJob.argtypes = [HANDLE, HANDLE, ctypes.POINTER(BOOL)]
    k.IsProcessInJob.restype = BOOL
    k.TerminateJobObject.argtypes = [HANDLE, wintypes.UINT]
    k.TerminateJobObject.restype = BOOL
    k.TerminateProcess.argtypes = [HANDLE, wintypes.UINT]
    k.TerminateProcess.restype = BOOL
    k.ResumeThread.argtypes = [HANDLE]
    k.ResumeThread.restype = DWORD
    k.WaitForSingleObject.argtypes = [HANDLE, DWORD]
    k.WaitForSingleObject.restype = DWORD
    k.GetExitCodeProcess.argtypes = [HANDLE, ctypes.POINTER(DWORD)]
    k.GetExitCodeProcess.restype = BOOL
    k.CloseHandle.argtypes = [HANDLE]
    k.CloseHandle.restype = BOOL
    k.ReOpenFile.argtypes = [HANDLE, DWORD, DWORD, DWORD]
    k.ReOpenFile.restype = HANDLE
    k.DuplicateHandle.argtypes = [HANDLE, HANDLE, HANDLE, ctypes.POINTER(HANDLE), DWORD, BOOL,
                                  DWORD]
    k.DuplicateHandle.restype = BOOL
    k.GetCurrentProcess.argtypes = []
    k.GetCurrentProcess.restype = HANDLE
    k.SetHandleInformation.argtypes = [HANDLE, DWORD, DWORD]
    k.SetHandleInformation.restype = BOOL
    k.GetFileSizeEx.argtypes = [HANDLE, ctypes.POINTER(ctypes.c_longlong)]
    k.GetFileSizeEx.restype = BOOL
    u.CreateAppContainerProfile.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                            ctypes.c_void_p, DWORD,
                                            ctypes.POINTER(ctypes.c_void_p)]
    u.CreateAppContainerProfile.restype = ctypes.c_long
    u.DeleteAppContainerProfile.argtypes = [wintypes.LPCWSTR]
    u.DeleteAppContainerProfile.restype = ctypes.c_long
    a.FreeSid.argtypes = [ctypes.c_void_p]
    a.FreeSid.restype = ctypes.c_void_p


_signatures()


class _SetupError(Exception):
    """A step of the boundary failed: never a verdict on the media."""


def _check(ok, what: str):
    if not ok:
        raise _SetupError(f"{what} failed ({ctypes.get_last_error()})")
    return ok


def _pieces() -> Path | str:
    from .windows_payloads import packaged_file

    try:
        ffmpeg = packaged_file("tools/ffmpeg/ffmpeg.exe")
        ffprobe = packaged_file("tools/ffmpeg/ffprobe.exe")
    except (FileNotFoundError, ValueError) as error:
        return f"the packaged FFmpeg build is unavailable ({error})"
    if ffmpeg is None or ffprobe is None:
        return "audio input on Windows needs the packaged app's FFmpeg build"
    return ffmpeg.parent


def sweep_profiles() -> int:
    """Delete run profiles a crashed engine left behind (each run deletes its own)."""
    removed = 0
    try:
        mappings = winreg.OpenKey(winreg.HKEY_CURRENT_USER, _MAPPINGS)
    except OSError:
        return 0
    with mappings:
        monikers = []
        index = 0
        while True:
            try:
                sid = winreg.EnumKey(mappings, index)
            except OSError:
                break
            index += 1
            try:
                with winreg.OpenKey(mappings, sid) as mapping:
                    moniker = winreg.QueryValueEx(mapping, "Moniker")[0]
            except OSError:
                continue
            prefix = PROFILE_PREFIX.casefold()
            if isinstance(moniker, str) and moniker.casefold().startswith(prefix):
                monikers.append(moniker)
    for moniker in monikers:
        if _userenv.DeleteAppContainerProfile(moniker) == 0:
            removed += 1
    return removed


_swept = False


def requirements() -> str | None:
    """The packaged FFmpeg build; the probe's launches then prove the boundary itself."""
    global _swept
    pieces = _pieces()
    if isinstance(pieces, str):
        return pieces
    if not _swept:
        _swept = True
        sweep_profiles()
    return None


def _reopen(handle: int, access: int, flags: int, what: str) -> int:
    """A fresh open of the same file for the worker: its own position, only ``access``."""
    reopened = _k32.ReOpenFile(handle, access, FILE_SHARE_ALL, flags)
    if not reopened or reopened == HANDLE(-1).value:
        raise _SetupError(f"reopening the {what} failed ({ctypes.get_last_error()})")
    if not _k32.SetHandleInformation(reopened, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT):
        error = ctypes.get_last_error()
        _k32.CloseHandle(reopened)
        raise _SetupError(f"marking the {what} for the worker failed ({error})")
    return reopened


def _readonly_reopen(handle: int) -> int:
    return _reopen(handle, GENERIC_READ, 0, "audio input")


def _output_reopen(handle: int, what: str) -> int:
    # Read and write, never delete (it cannot rename its output away), and write-through, so
    # its writes run at the disk's pace rather than the memory cache's while the watch looks.
    return _reopen(handle, GENERIC_READ | GENERIC_WRITE, FILE_FLAG_WRITE_THROUGH, what)


def _new_job() -> int:
    job = _check(_k32.CreateJobObjectW(None, None), "creating the worker Job")
    try:
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = LIMIT_FLAGS
        info.BasicLimitInformation.ActiveProcessLimit = 1
        info.BasicLimitInformation.PerProcessUserTimeLimit = _CPU_SECONDS * 10_000_000
        info.ProcessMemoryLimit = _ADDRESS_BYTES
        _check(_k32.SetInformationJobObject(job, JOB_EXTENDED_LIMITS, ctypes.byref(info),
                                            ctypes.sizeof(info)), "setting the worker Job limits")
    except BaseException:
        _k32.CloseHandle(job)
        raise
    return job


def _verify_job(job: int, process: int) -> None:
    member = BOOL()
    _check(_k32.IsProcessInJob(process, job, ctypes.byref(member)), "checking Job membership")
    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    _check(_k32.QueryInformationJobObject(job, JOB_EXTENDED_LIMITS, ctypes.byref(info),
                                          ctypes.sizeof(info), None), "reading the Job limits")
    basic = info.BasicLimitInformation
    if (not member.value or basic.LimitFlags & LIMIT_FLAGS != LIMIT_FLAGS
            or basic.ActiveProcessLimit != 1 or info.ProcessMemoryLimit != _ADDRESS_BYTES
            or basic.PerProcessUserTimeLimit != _CPU_SECONDS * 10_000_000):
        raise _SetupError("the worker Job does not hold its limits")


def _written(job: int) -> int:
    info = JOBOBJECT_BASIC_AND_IO_ACCOUNTING_INFORMATION()
    if not _k32.QueryInformationJobObject(job, JOB_BASIC_AND_IO_ACCOUNTING, ctypes.byref(info),
                                          ctypes.sizeof(info), None):
        return -1
    return info.IoInfo.WriteTransferCount


def _size(handle: int) -> int:
    size = ctypes.c_longlong()
    return size.value if _k32.GetFileSizeEx(handle, ctypes.byref(size)) else -1


class _Watch(threading.Thread):
    """Stops the worker once the Job's writes pass the run's budget (Windows has no per-file
    size limit). While the worker runs it reads only the Job's write counter, against twice
    the cap for both outputs together; each file's size is checked once the worker has exited.
    Polling is frequent, not a hard bound: one write can pass the budget before it is seen.
    A counter that cannot be read stops the run as lost supervision, never as low usage."""

    def __init__(self, job: int, files: tuple[int, int], cap: int) -> None:
        super().__init__(name="audio-worker-watch", daemon=True)
        self.job, self.files, self.cap = job, files, cap
        self.done = Event()
        self.tripped = False
        self.lost = False

    def over(self) -> bool:
        """The final look, once the worker has exited: each file and every write it made."""
        sizes = [_size(handle) for handle in self.files]
        written = _written(self.job)
        if min(sizes) < 0 or written < 0:
            raise _SetupError("the worker's output accounting is unavailable")
        return any(size > self.cap for size in sizes) or written > 2 * self.cap

    def run(self) -> None:
        # While it runs, only the Job's write counter: a file-size query waits behind the
        # worker's writes in progress, the counter does not. time.sleep has millisecond
        # resolution on Windows (a high-resolution timer).
        budget = 2 * self.cap
        while not self.done.is_set():
            written = _written(self.job)
            if written < 0:
                self.lost = True
                _k32.TerminateJobObject(self.job, STOPPED)
                return
            if written > budget:
                self.tripped = True
                _k32.TerminateJobObject(self.job, OUTPUT_LIMIT)
                return
            time.sleep(WATCH_SECONDS)


def _environment() -> str:
    """The worker's whole environment. Windows points TEMP, TMP and LOCALAPPDATA at the run's
    own AppContainer folders, and refuses to start an AppContainer when they are missing."""
    root = os.environ.get("SystemRoot") or "C:\\Windows"
    values = {"SystemRoot": root}
    for name in ("TEMP", "TMP", "LOCALAPPDATA"):
        values[name] = os.environ.get(name) or root
    return "\0".join(f"{key}={value}" for key, value in values.items()) + "\0\0"


def launch(worker: str, args: list[str], *, stdin: int, stdout: int, stderr: int, cap: int,
           deadline: float, stop: Event, mitigations: int = MITIGATIONS) -> tuple[int, bool]:
    """Run ``worker`` inside the boundary; return (exit code, output cap tripped).

    ``stdin``, ``stdout`` and ``stderr`` are inheritable handles owned by the caller. Raises
    _SetupError when any step of the boundary fails, _StoppedError on ``stop`` and ValueError
    when ``deadline`` passes; the worker is stopped and waited for before any of them leaves.
    """
    if not Path(worker).is_absolute():
        raise _SetupError("the worker path is not absolute")
    container = ctypes.c_void_p()
    name = f"{PROFILE_PREFIX}{secrets.token_hex(12)}"
    result = _userenv.CreateAppContainerProfile(name, "Odin Desktop media worker",
                                                "One audio worker run", None, 0,
                                                ctypes.byref(container))
    if result != 0:
        raise _SetupError(f"creating the worker's AppContainer failed ({result & 0xFFFFFFFF:#x})")
    job = attributes = process = thread = None
    watch = None
    assigned = False
    try:
        job = _new_job()
        capabilities = SECURITY_CAPABILITIES(container.value, None, 0, 0)
        handles = (HANDLE * 3)(stdin, stdout, stderr)
        child_policy = DWORD(PROCESS_CREATION_CHILD_PROCESS_RESTRICTED)
        packages_policy = DWORD(PROCESS_CREATION_ALL_APPLICATION_PACKAGES_OPT_OUT)
        policy = ctypes.c_ulonglong(mitigations)
        entries = [(PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES, capabilities),
                   (PROC_THREAD_ATTRIBUTE_HANDLE_LIST, handles),
                   (PROC_THREAD_ATTRIBUTE_CHILD_PROCESS_POLICY, child_policy),
                   (PROC_THREAD_ATTRIBUTE_ALL_APPLICATION_PACKAGES_POLICY, packages_policy)]
        if mitigations:
            entries.append((PROC_THREAD_ATTRIBUTE_MITIGATION_POLICY, policy))
        size = _SIZE_T()
        _k32.InitializeProcThreadAttributeList(None, len(entries), 0, ctypes.byref(size))
        attributes = ctypes.create_string_buffer(size.value)
        _check(_k32.InitializeProcThreadAttributeList(attributes, len(entries), 0,
                                                      ctypes.byref(size)),
               "preparing the worker's attributes")
        try:
            for attribute, value in entries:
                _check(_k32.UpdateProcThreadAttribute(attributes, 0, attribute,
                                                      ctypes.byref(value), ctypes.sizeof(value),
                                                      None, None),
                       f"setting worker attribute {attribute:#x}")
            startup = STARTUPINFOEXW()
            startup.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
            startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES
            startup.StartupInfo.hStdInput = stdin
            startup.StartupInfo.hStdOutput = stdout
            startup.StartupInfo.hStdError = stderr
            startup.lpAttributeList = ctypes.cast(attributes, ctypes.c_void_p)
            command = ctypes.create_unicode_buffer(subprocess.list2cmdline([worker, *args]))
            block = _environment()
            environment = ctypes.create_unicode_buffer(block, len(block) + 1)
            info = PROCESS_INFORMATION()
            _check(_k32.CreateProcessW(
                worker, command, None, None, True,
                EXTENDED_STARTUPINFO_PRESENT | CREATE_SUSPENDED | DETACHED_PROCESS
                | CREATE_UNICODE_ENVIRONMENT, environment, str(Path(worker).parent),
                ctypes.byref(startup), ctypes.byref(info)), "starting the worker")
            process, thread = info.hProcess, info.hThread
        finally:
            _k32.DeleteProcThreadAttributeList(attributes)
        # Suspended until it is proven inside its Job with every limit in place.
        _check(_k32.AssignProcessToJobObject(job, process), "placing the worker in its Job")
        assigned = True
        _verify_job(job, process)
        if _written(job) < 0:
            raise _SetupError("the worker's output accounting is unavailable")
        started = _Watch(job, (stdout, stderr), cap)
        started.start()
        watch = started
        if _k32.ResumeThread(thread) == INFINITE:
            raise _SetupError(f"starting the worker's thread failed ({ctypes.get_last_error()})")
        while True:
            if stop.is_set():
                raise _StoppedError
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise ValueError("Audio processing exceeded the worker time limit.")
            waited = _k32.WaitForSingleObject(process, max(1, int(min(remaining, 0.1) * 1000)))
            if waited == WAIT_OBJECT_0:
                break
            if waited != WAIT_TIMEOUT:
                raise _SetupError(f"waiting for the worker failed ({ctypes.get_last_error()})")
        code = DWORD()
        _check(_k32.GetExitCodeProcess(process, ctypes.byref(code)), "reading the worker's exit")
        watch.done.set()
        watch.join()
        if watch.lost:
            raise _SetupError("the worker's output accounting is unavailable")
        # A run that passed the caps between the last look and its exit is refused too.
        return code.value, watch.tripped or watch.over()
    finally:
        if process is not None and _k32.WaitForSingleObject(process, 0) != WAIT_OBJECT_0:
            # The Job ends the worker only once the worker is in it; otherwise (a failed
            # assignment leaves it suspended outside) the worker itself is ended. Every wait
            # is bounded, so a run's cleanup can never hold its caller forever.
            if not (assigned and _k32.TerminateJobObject(job, STOPPED)):
                _k32.TerminateProcess(process, STOPPED)
            if _k32.WaitForSingleObject(process, _EXIT_WAIT_MS) != WAIT_OBJECT_0:
                _k32.TerminateProcess(process, STOPPED)
                _k32.WaitForSingleObject(process, _EXIT_WAIT_MS)
        if watch is not None:
            watch.done.set()
            watch.join()
        for handle in (thread, process, job):
            if handle:
                _k32.CloseHandle(handle)
        _adv.FreeSid(container)
        # The run's profile and its folders go with it; a failed delete is swept later.
        _userenv.DeleteAppContainerProfile(name)


def run(
    program: str,
    args: list[str],
    *,
    source: BinaryIO,
    output: BinaryIO,
    diagnostics: BinaryIO,
    output_limit: int,
    stop: Event,
    probe_deadline: float | None = None,
) -> None:
    if stop.is_set():
        raise _StoppedError
    checking = probe_deadline is not None
    deadline = monotonic() + _WALL_SECONDS if probe_deadline is None else probe_deadline
    if deadline <= monotonic():
        raise ValueError("Audio processing exceeded the worker time limit.")
    source.seek(0)
    output.seek(0)
    output.truncate()
    diagnostics.seek(0)
    diagnostics.truncate()
    folder = _pieces()
    if isinstance(folder, str):
        raise _start_error("The isolated audio worker is unavailable on this host.", folder,
                           checking=checking)
    owned: list[int] = []
    try:
        try:
            owned.append(stdin := _readonly_reopen(msvcrt.get_osfhandle(source.fileno())))
            owned.append(stdout := _output_reopen(msvcrt.get_osfhandle(output.fileno()),
                                                  "audio output"))
            owned.append(stderr := _output_reopen(msvcrt.get_osfhandle(diagnostics.fileno()),
                                                  "worker diagnostics"))
            code, tripped = launch(str(folder / f"{program}.exe"), args, stdin=stdin,
                                   stdout=stdout, stderr=stderr,
                                   cap=max(output_limit, _DIAGNOSTIC_BYTES), deadline=deadline,
                                   stop=stop)
        except _SetupError as error:
            raise _start_error("The isolated audio worker could not start on this host.",
                               f"Windows sandbox setup: {error}", checking=checking) from None
    finally:
        for handle in owned:
            _k32.CloseHandle(handle)

    if tripped:
        raise ValueError("Audio processing exceeded the worker output limit.")
    diagnostics.seek(0, 2)
    if diagnostics.tell() > _DIAGNOSTIC_BYTES:
        raise ValueError("Audio processing exceeded the diagnostic limit.")
    diagnostics.seek(0)
    if code:
        message = diagnostics.read(_DIAGNOSTIC_BYTES)
        reason = ""
        if code in LOADER_FAILURES:
            reason = f"{program} could not load in the sandbox ({code:#x})"
        elif message.startswith((b"Unrecognized option 'fd'", b"Unknown protocol 'fd'")):
            reason = f"{program} lacks the fd protocol required by FFmpeg 6.1 or newer"
        if reason:
            raise _start_error("The isolated audio worker could not start on this host.", reason,
                               checking=checking)
        raise ValueError("Audio is unsupported, damaged, encrypted, or exceeded worker limits.")
    output.seek(0, 2)
    if output.tell() > output_limit:
        raise ValueError("Audio processing exceeded the worker output limit.")
    output.seek(0)
