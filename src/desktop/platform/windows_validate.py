"""This Windows computer uses Odin's Windows probes, with the packaged curl policy
and its own foreground shells excluded from process matches. The handler identifies
this machine by the bound lease; other hosts keep their own OS-specific probes.
"""
from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar

from ...tools.windows_host.windows_validate import POWERSHELL_START as POWERSHELL_START
from ...tools.windows_host.windows_validate import windows_probe as _windows_probe
from .windows_payloads import curl_policy_args, packaged_root

# (is this alias this computer?, the run's default host)
VALIDATION_HOSTS: ContextVar[tuple[Callable[[str], bool], str | None] | None] = ContextVar(
    "windows_validation_hosts", default=None)


def build_command(check, host_os: str = "linux") -> str | None:
    """``_build_command`` on Windows: this computer's probes, Odin's for other hosts (by the
    platform each declares)."""
    from ...tools.post_validation import _build_command

    hosts = VALIDATION_HOSTS.get()
    if (hosts is not None and check.type != "command"
            and hosts[0](check.host or hosts[1] or "localhost")):
        return windows_probe(check)
    return _build_command.linux_original(check, host_os)


def windows_probe(check) -> str | None:
    if check.type == "http" and packaged_root() is not None:
        from .windows_helpers import curl_exe

        return _windows_probe(check, curl_argv=[curl_exe(), *curl_policy_args()])
    if check.type == "process":
        from .windows_exec import FOREGROUND_HELPER

        return _windows_probe(check, extra_helpers=((FOREGROUND_HELPER,),))
    return _windows_probe(check)
