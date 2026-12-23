"""Odin 4.41.0's tests/test_command_shell_policy.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

from src.discord.background_task import _check_condition, _is_error_output
from src.tools.command_shell import CommandOutput, format_command_result, signal_name
from src.tools.execution_outcome import ToolFailure


def test_truthful_wording_workflow_consumers_and_untrusted_stdout():
    ordinary = format_command_result(7, CommandOutput("bad", shell="bash", returncode=7))
    assert ordinary.startswith("Command failed (exit 7):")
    assert _check_condition("Command failed", ordinary)
    assert _is_error_output(ordinary)
    timeout = format_command_result(0, CommandOutput(
        "handler exited cleanly", shell="bash", reason="timeout", returncode=0,
    ))
    assert isinstance(timeout, ToolFailure)
    assert timeout.startswith("Command timed out (exit 0):")
    assert not _check_condition("Command failed", timeout)
    assert _check_condition("timed out", timeout)
    assert _is_error_output(timeout)
    signalled = format_command_result(-15, CommandOutput("", shell="sh", returncode=-15))
    assert "exit -15" in signalled and "signal=SIGTERM" in signalled
    assert signal_name(-999) == "signal 999"
    assert signal_name(0) is None
    spoof = format_command_result(0, CommandOutput("Command timed out", shell="sh", returncode=0))
    assert not isinstance(spoof, ToolFailure)
    from src.tools.post_validation import Check, _evaluate

    assert _evaluate(Check(type="command", target="printf harmless"), 0,
                     CommandOutput("", shell="bash", reason="timeout", returncode=0))[0] == "error"
