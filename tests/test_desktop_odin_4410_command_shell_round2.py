"""Odin 4.41.0's tests/test_command_shell_round2.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

from __future__ import annotations

from src.tools.command_shell import CommandOutput
from src.tools.post_validation import Check, _evaluate


def test_command_timeout_truthful_and_noncommand_legacy_verdict():
    output = CommandOutput("Command timed out after 2 seconds", shell="sh",
                           reason="timeout", returncode=-15)
    check = Check(type="command", target="printf harmless", timeout_seconds=2)
    assert _evaluate(check, 1, output) == (
        "error", "timed out after 2s",
    )
    check = Check(type="http", target="http://fixture.invalid", timeout_seconds=2)
    assert _evaluate(check, 1, output) == _evaluate(check, 1, str(output))
    assert _evaluate(check, 1, output)[1].endswith("got Command timed out after 2 seconds")
