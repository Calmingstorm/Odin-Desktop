"""Odin 4.37.0 to 4.41.0 on macOS: the carried fixes in the bodies the Mac replaces.

- A local command that asks a question gets end-of-file, not the terminal Odin came from.
- A command that never ran says so, so validate_action does not take its text for output, and
  the privacy hint keeps that.
- The connection test finds its answer after a login banner (#916). Its cases are the Linux ones.
"""
from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from src.desktop.platform import macos_jobs
from src.tools.bulkhead import BulkheadFullError
from src.tools.command_shell import CommandUnavailable
from tests.test_desktop_host_enrollment_lifecycle import (  # noqa: F401 (the Linux cases)
    test_a_banner_is_never_a_changed_host_key,
    test_a_changed_host_key_is_recognized_and_explained,
    test_platform_is_the_probes_own_line,
    test_the_real_probe_is_found_after_a_banner,
)


async def test_a_question_gets_end_of_file_not_a_terminal(monkeypatch):
    # An Odin started from a terminal, whose next line is somebody else's.
    reader, writer = os.pipe()
    saved = os.dup(0)
    try:
        os.write(writer, b"typed by the owner\n")
        os.dup2(reader, 0)
        code, output = await macos_jobs.run_local_command(
            'read -r answer; echo "status $? answer [$answer]"', timeout=10)
    finally:
        os.dup2(saved, 0)
        for fd in (saved, reader, writer):
            os.close(fd)
    assert (code, output.strip()) == (0, "status 1 answer []")


async def test_a_command_that_never_ran_says_so(monkeypatch):
    async def refused(*_args, **_kwargs):
        raise OSError("Operation not permitted: '/Users/example/Desktop'")

    monkeypatch.setattr(macos_jobs, "create_supervised_shell", refused)
    code, output = await macos_jobs.run_local_command("true", timeout=5)
    assert code == 1 and output.startswith("Local exec error: ")
    assert isinstance(output, CommandUnavailable)
    hinted = macos_jobs.with_privacy_hint(code, output)
    assert isinstance(hinted, CommandUnavailable) and hinted.startswith(output)

    class Full:
        def acquire(self):
            raise BulkheadFullError("subprocess", 1, 1)

    fake = SimpleNamespace(bulkheads={"subprocess": Full()},
                           config=SimpleNamespace(command_timeout_seconds=5),
                           _command_shell_mode=lambda: "sh",
                           _ensure_local_workspace=lambda: None)
    code, output = await macos_jobs.exec_command(fake, "127.0.0.1", "true")
    assert code == 1 and "bulkhead full" in output and isinstance(output, CommandUnavailable)


async def test_a_commands_own_failure_stays_its_answer():
    code, output = await macos_jobs.run_local_command("echo no; exit 3", timeout=10)
    assert (code, output.strip()) == (3, "no") and not isinstance(output, CommandUnavailable)


@pytest.mark.parametrize("text", ["plain", CommandUnavailable("Error: never ran")])
def test_the_privacy_hint_leaves_other_text_alone(text):
    assert macos_jobs.with_privacy_hint(1, text) is text
