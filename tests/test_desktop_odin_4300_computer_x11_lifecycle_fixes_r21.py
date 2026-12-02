"""Native-shaped protocol regressions, with no display connection or input."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.computer.runtime import x11_app_scope
from tests.test_computer_x11_app_scope_r5 import Display, Window
from tests.test_computer_x11_attached_r5 import backend, reply, sources


def text_property(value, encoding):
    return SimpleNamespace(format=8, bytes_after=0, value=value, property_type=encoding)


@pytest.fixture
def native(monkeypatch):
    display = Display()
    # Real GetProperty replies declare a type, including legacy STRING.
    display.target.props["WM_CLASS"] = text_property(b"xed\0Xed\0", "STRING")
    display.target.props["WM_NAME"] = text_property(b"Untitled", "STRING")
    monkeypatch.setattr(
        x11_app_scope, "_process_identity", lambda pid: {"pid": pid, "start_ticks": 101}
    )
    checker = x11_app_scope.AppScope(display)
    monitor = SimpleNamespace(x=0, y=0, width=800, height=600)
    return display, checker, monitor


class TopologyWorker:
    """Pipe endpoint that emits a final census only when its owner closes stdin."""

    def __init__(self, census):
        self.stdin = self.stdout = self
        self.returncode = None
        self.closed = asyncio.Event()
        self.reads = 0
        self.census = census

    def write(self, _data):
        pass

    async def drain(self):
        pass

    def close(self):
        self.returncode = 0
        self.closed.set()

    async def wait(self):
        await self.closed.wait()
        return self.returncode

    async def readline(self):
        self.reads += 1
        if self.reads == 1:
            return (
                json.dumps(
                    {
                        "ok": True,
                        "event": "topology_ready",
                        "topology_revision": 1,
                        "power_status": "on",
                        "sources": [],
                    }
                ).encode()
                + b"\n"
            )
        await self.closed.wait()
        if self.reads == 2 and self.census is not None:
            return json.dumps(self.census).encode() + b"\n"
        return b""


def census(ok=True):
    return {"event": "shared_identity_at_close", "ok": ok, "device_identity": [11, 12]}


@pytest.mark.asyncio
@pytest.mark.parametrize("sequence,modal", [(False, False), (True, False), (False, True)])
async def test_native_focus_excursion_is_published_for_recovery_coordinator(
    native, monkeypatch, sequence, modal
):
    display, checker, monitor = native
    previous = checker.snapshot(monitor)
    assert previous["modal"] is False
    other = Window(display, 30, display.root)
    other.props = dict(display.target.props)
    display.windows[30], display.owners[30] = other, 1234
    display.focus = other
    if modal:
        atom = checker._atom
        monkeypatch.setattr(
            checker, "_atom", lambda name: 700 if name == "_NET_WM_STATE_MODAL" else atom(name)
        )
        other.props["_NET_WM_STATE"] = [700]
    excursion = checker.snapshot(monitor)
    assert excursion != previous and excursion["modal"] is modal
    value = backend(input_enabled=True)
    value._started = True
    value._selected = "monitor"
    value._sources = {"monitor": sources()[0]}
    value._scope = previous
    capture = AsyncMock(
        side_effect=[{**reply(), "input_scope": excursion}, {**reply(), "input_scope": previous}]
    )
    monkeypatch.setattr(value, "_read_worker", capture)
    frame = await (value.observe_sequence() if sequence else value.observe())
    # Slice 1 removed hidden capture retries: the coordinator, not observe,
    # decides whether the exact target may recover after a sampled excursion.
    assert capture.await_count == 1
    assert value._scope == excursion
    assert (frame.modal is not None) is modal


@pytest.mark.asyncio
async def test_native_focus_capture_does_not_spin_waiting_for_old_epoch(native, monkeypatch):
    display, checker, monitor = native
    previous = checker.snapshot(monitor)
    display.focus = display.target
    changed = checker.snapshot(monitor)
    value = backend(input_enabled=True)
    value._started = True
    value._selected = "monitor"
    value._sources = {"monitor": sources()[0]}
    value._scope = previous
    capture = AsyncMock(return_value={**reply(), "input_scope": changed})
    monkeypatch.setattr(value, "_read_worker", capture)
    await value.observe()
    assert capture.await_count == 1
    assert value._scope == changed
