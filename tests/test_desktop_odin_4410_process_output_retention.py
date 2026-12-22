"""Odin 4.41.0's tests/test_process_output_retention.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

from __future__ import annotations

import json
import shlex
import sys

import pytest

from src.discord.response_guards import truncate_tool_output
from src.llm.secret_scrubber import scrub_output_secrets
from src.tools.process_manager import ProcessRegistry


def page(raw):
    assert len(raw) <= 12000
    assert truncate_tool_output(raw) == raw
    assert scrub_output_secrets(raw) == raw
    return json.loads(raw)


@pytest.fixture
def no_lifetime(monkeypatch):
    monkeypatch.setattr("src.async_utils.fire_and_forget", lambda coro, **kw: coro.close())


async def local_job(tmp_path, text):
    reg = ProcessRegistry(workspace=str(tmp_path), retention_dir=tmp_path / "evidence")
    command = shlex.join([sys.executable, "-c", f"import sys;sys.stdout.write({text!r})"])
    await reg.start("localhost", command)
    pid = next(iter(reg._processes))
    await reg.poll(pid, wait_seconds=10)
    return reg, reg._processes[pid]


@pytest.mark.asyncio
async def test_local_escape_heavy_reconstruction_secret_boundary_and_unicode(tmp_path, no_lifetime):
    text = ("\"\\\n\t\x00世界" * 1800) + "password=fixture-secret-value\nend\n"
    reg, info = await local_job(tmp_path, text)
    cursor, offset, parts = info.generation + ":0", 0, []
    while True:
        result = page(await reg.poll(
            info.pid, cursor=cursor, offset=0, limit=8000,
        ))
        start, end = result["shown_intervals"][0]
        assert start == offset and end > start
        parts.append(result["text"])
        offset, cursor = end, result["cursor"]
        if cursor is None:
            break
    assert "fixture-secret-value" not in "".join(parts)
    masked = text.replace("password=fixture-secret-value", "*" * 29).encode()
    assert "".join(parts).encode() == masked
    assert "boundary" in await reg.poll(info.pid, offset=text.encode().index("世".encode()) + 1)
    # #854: the PID exists, so an unknown generation is a cursor error.
    assert "invalid cursor" in await reg.poll(info.pid, cursor="0" * 32 + ":0")
    assert "budget" in await reg.poll(info.pid, offset=0, max_chars=30)
    reg._expire_output(info)
