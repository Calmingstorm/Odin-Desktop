"""Odin 4.41.0's tests/test_computer_x11_attached_r10_extra.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

import asyncio
import json
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from src.computer.runtime import x11_attached as attached


@pytest.fixture(autouse=True)
def no_native_spawn(monkeypatch):
    async def forbidden(*args, **kwargs):
        pytest.fail("unexpected native worker spawn")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", forbidden)


def backend(**kwargs):
    return attached.X11AttachedBackend(
        enabled=True, display_name=":177", monitor_names=["fake"], **kwargs)


class Process:
    pid = 700

    def __init__(self, lines=(), waits=()):
        self.lines = iter(lines)
        self.waits = iter(waits)
        self.stdin = self.stdout = self
        self.returncode = None
        self.writes = []
        self.closed = False
        self.signals = []

    async def readline(self):
        return next(self.lines, b"")

    def write(self, data):
        self.writes.append(json.loads(data))

    async def drain(self):
        pass

    def close(self):
        self.closed = True

    async def wait(self):
        result = next(self.waits, 0)
        if isinstance(result, BaseException):
            raise result
        self.returncode = result
        return result

    def terminate(self):
        self.signals.append("terminate")
        raise ProcessLookupError

    def kill(self):
        self.signals.append("kill")
        raise ProcessLookupError


@pytest.mark.asyncio
@pytest.mark.parametrize("payload,reason", [
    (b'{"ok":true,"read_id":"' + b'a' * 32 + b'"}\n', None),
    (b'[]\n', "capture_unavailable"),
    (b'{"ok":false,"read_id":"' + b'a' * 32 + b'"}\n', "capture_unavailable"),
    (b'{"ok":true}\n', "capture_unavailable"),
    (b'{"ok":true,"read_id":"' + b'b' * 32 + b'"}\n', "capture_unavailable"),
    (b'not json\n', "capture_unavailable"), (b'{}', "capture_reply_limit"),
])
async def test_capture_protocol_and_reaping(monkeypatch, payload, reason):
    b, child = backend(), Process([payload])
    spawn = AsyncMock(return_value=child)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(attached.uuid, "uuid4", lambda: UUID("a" * 32))
    if reason:
        with pytest.raises(attached.AttachedFailure, match=reason):
            await b._read_worker("sources")
        assert child.closed and not b._children and b._read_child is None
    else:
        assert await b._read_worker("sources") == {"ok": True}
        assert not child.closed and b._children == {child} and b._read_child is child
        assert (await b.pause())["released"] is True
    assert child.closed and not b._children
    assert len(child.writes) == 1 and child.writes[0]["operation"] == "sources"
    assert child.writes[0]["read_id"] == "a" * 32
    assert spawn.await_args.args[-1] == "--persistent"
