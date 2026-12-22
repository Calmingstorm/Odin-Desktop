"""Odin 4.41.0's tests/test_local_supervisor.py: the cases his 4.37.0 to 4.41.0 changed or added."""

import os

import pytest

from src.tools.local_supervisor import shutdown_local_supervisors
from src.tools.ssh import run_local_command


@pytest.fixture(autouse=True)
async def settle():
    yield
    await shutdown_local_supervisors()


async def test_a_command_does_not_read_odins_own_input():
    """#906: started from a terminal, a command that asked a question waited
    for the tool timeout, and took what was typed there."""
    reader, writer = os.pipe()
    os.write(writer, b'typed for Odin\n')
    os.close(writer)  # so the last read ends even if the command took the line
    saved = os.dup(0)
    try:
        os.dup2(reader, 0)
        code, output = await run_local_command(
            'read -r answer; printf "answer: [%s]" "$answer"', timeout=10)
        left = os.read(reader, 100)
    finally:
        os.dup2(saved, 0)
        for fd in (saved, reader):
            os.close(fd)
    assert (code, output) == (0, 'answer: []')
    assert left == b'typed for Odin\n'


async def test_local_command_stdin_is_devnull():
    # Odin started from a terminal has a tty on fd 0; local commands must not
    # inherit it (a prompting command would then wait for the tool timeout).
    controller, terminal = os.openpty()
    saved = os.dup(0)
    try:
        os.dup2(terminal, 0)
        code, output = await run_local_command(
            'if [ -t 0 ]; then printf tty; '
            'else read -r answer; printf "answer: [%s]" "$answer"; fi',
            timeout=5)
    finally:
        os.dup2(saved, 0)
        for fd in (saved, terminal, controller):
            os.close(fd)
    assert code == 0 and output == 'answer: []'
