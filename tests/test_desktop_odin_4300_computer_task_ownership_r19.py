"""Cancellation/GC behaviour without a desktop, native input, or source assertions."""

import asyncio

import pytest

from src.computer.controller import ComputerController
from src.computer.models import RequestContext
from src.computer.store import ComputerStore
from tests.test_computer_contract_r1 import Stub


@pytest.fixture
async def rig(tmp_path):
    store = ComputerStore(tmp_path / "db", tmp_path / "evidence")
    backend = Stub()
    controller = ComputerController(store, lambda _: backend, lambda _: True, enabled=True)
    context = RequestContext("owner", "channel", "turn", "host")
    try:
        yield controller, backend, context
    finally:
        await controller.close()
        store.close()


async def test_firing_watchdog_does_not_join_its_own_stop(rig):
    controller, backend, context = rig
    grant = await controller.session(context, {"operation": "start", "app": "profile"})
    sid = grant["session_id"]
    old = controller._watchdogs.pop(sid)
    old.cancel()
    await asyncio.gather(old, return_exceptions=True)
    # The interval only paces checks; the live deadline decides when it fires.
    controller._live[sid].deadline = controller.monotonic() - 1
    timer = asyncio.create_task(controller._deadline(sid, 0))
    controller._watchdogs[sid] = timer
    await asyncio.wait_for(timer, 0.5)
    assert not timer.cancelled()
    assert sid not in controller._watchdogs and sid not in controller._stops
    assert controller.store.get_session(sid).state == "cancelled"
    assert backend.stopped


async def test_stop_without_live_adapter_still_drains_watchdog(rig):
    controller, _backend, context = rig
    grant = controller.store.create_session(context, "profile")
    # A real watchdog exits by itself without a live adapter; stand in a pending one.
    timer = asyncio.create_task(asyncio.sleep(60))
    controller._watchdogs[grant.session_id] = timer
    result = await controller._stop(grant.session_id, "closed")
    assert timer.done() and timer.cancelled()
    assert grant.session_id not in controller._watchdogs
    assert result["state"] == "quarantined"


