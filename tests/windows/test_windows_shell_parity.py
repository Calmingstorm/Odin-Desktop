"""Odin #946 on a real local Windows PowerShell 5.1, not the SSH transport."""
from __future__ import annotations

import pytest

from src.desktop.platform import windows_exec as shell


@pytest.mark.parametrize("command, expected, marker", [
    ("cmd.exe /d /c 'echo warning 1>&2' 2>&1", 0, "warning"),
    ("cmd.exe /d /c 'echo warning 1>&2 & exit /b 7' 2>&1", 7, "warning"),
    ("begin { 'started' }", 0, "started"),
    ("process { 'middle'; cmd.exe /c exit 5 } # trailing", 5, "middle"),
    ("param($x='named')\nbegin { $x } process { 'step' } end { cmd.exe /c exit 256 }",
     256, "named"),
    ("begin { 'hello' } end { 'last'; Write-Error 'failure' }", 1, "failure"),
    ("$s = @'\nO'Brien\n'@\n$s", 0, "O'Brien"),
])
async def test_last_statement_in_its_own_block(command, expected, marker):
    code, output = await shell.run_local_command(command, timeout=60)
    assert code == expected and marker in output, (code, output)


async def test_large_command_reaches_user_code_without_the_handoff_variable():
    command = ("# " + "'" * 10500 + "\n"
               "if (Get-ChildItem Env:ODIN_COMMAND_????????????????????????????????) { exit 7 }\n"
               "'complete'")
    code, output = await shell.run_local_command(command, timeout=60)
    assert (code, output.strip()) == (0, "complete")
