"""Odin 4.27.0's live X11 reconcile through Desktop's owner management (real authority).

Records -> Computer use -> Reconcile on a stuck session whose X11 controller is
still running reaches the controller's live path. The owner's management service
supplies the probe's authority recheck. Native edges are stubs.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.computer.models import ManagementContext, RequestContext
from src.desktop.management import MethodError
from tests.test_desktop_computer_binding import management_graph as binding_management

management_graph = binding_management  # real owner authority and management service

BOOT = "12345678-1234-1234-1234-123456789abc"
PROOF = {"reconciled": True, "proof_scope": "recorded_synthetic_devices_only",
         "physical_release_proven": False}


def stuck_live_session(g, *, owner=None, proof=PROOF):
    started = RequestContext(owner or g.owner.owner_id, "retained-conversation",
                             "retained-turn", "localhost")
    grant = g.store.create_session(started, environment="existing_session")
    g.store.record_runtime(grant, dict(
        version=1, session_id=grant.session_id, boot_id=BOOT, kind="processes",
        launch_pending=False, processes=[{"pid": 90000, "start_ticks": 100}],
        no_persistent_devices=False, input_was_enabled=True))
    grant = g.store.set_state(grant.session_id, "active")
    g.store.begin_action(grant, "uncertain-input", "payload", 10)
    g.store.record_cleanup(grant.session_id, {
        "stopped": False, "released": False, "applications_preserved": True,
        "owned_devices": "retained_inactive"}, clean=False)
    g.store.recover()  # a restart's recovery quarantines it, as for any stranded task
    helper = AsyncMock(return_value=dict(proof))
    live = SimpleNamespace(backend=SimpleNamespace(reconcile_owned_cleanup=helper),
                           capabilities=None, observations={}, revoked=False)
    g.controller._live[grant.session_id] = live
    return g.store.get_session(grant.session_id), helper, live


def closing_stop(g, live):
    async def stop(session_id, state):
        assert live.revoked is True
        g.controller._live.pop(session_id, None)
        g.store.set_state(session_id, state)

    return AsyncMock(side_effect=stop)


async def reconcile(g, grant):
    return await g.service.handle("computer.reconcile", {"session_id": grant.session_id,
                                                         "generation": grant.generation})


@pytest.mark.asyncio
async def test_exact_proof_closes_a_stuck_live_session_from_the_app(management_graph,
                                                                     monkeypatch):
    g = management_graph
    await g.service.start()
    grant, helper, live = stuck_live_session(g)
    stop = closing_stop(g, live)
    monkeypatch.setattr(g.controller, "_stop", stop)
    result = await reconcile(g, grant)
    assert helper.await_count == 1
    stop.assert_awaited_once_with(grant.session_id, "closed")
    assert result["session"]["state"] == "closed"
    assert result["readiness"]["management_available"] is True
    g.backend.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("proof", [
    {**PROOF, "reconciled": False},
    {**PROOF, "physical_release_proven": True},
    {**PROOF, "proof_scope": "everything"},
])
async def test_anything_but_exact_proof_keeps_it_quarantined(management_graph, monkeypatch,
                                                             proof):
    g = management_graph
    await g.service.start()
    grant, helper, live = stuck_live_session(g, proof=proof)
    stop = closing_stop(g, live)
    monkeypatch.setattr(g.controller, "_stop", stop)
    result = await reconcile(g, grant)
    assert helper.await_count == 1
    stop.assert_not_awaited()
    assert result["session"]["state"] == "quarantined"


@pytest.mark.asyncio
async def test_the_owner_manages_a_session_someone_else_started(management_graph, monkeypatch):
    """Odin 4.27.4 (#755): any admin controls every session; the owner is Desktop's admin."""
    g = management_graph
    await g.service.start()
    grant, helper, live = stuck_live_session(g, owner="foreign-owner")
    monkeypatch.setattr(g.controller, "_stop", closing_stop(g, live))
    status = await g.service.handle("computer.status", {})
    assert status["session"]["session_id"] == grant.session_id
    assert status["session"]["owner_id"] == "foreign-owner"
    assert status["session"]["sessions"][0]["session_id"] == grant.session_id
    assert (await reconcile(g, grant))["session"]["state"] == "closed"


@pytest.mark.asyncio
async def test_the_probe_recheck_follows_the_owner_authority(management_graph, monkeypatch):
    g = management_graph
    await g.service.start()
    assert g.controller.management_authority_check == g.service._authority_check
    seen = {}

    async def operator_session(context, operation, **params):
        seen["outside"] = g.service._authority_check(ManagementContext("someone", "localhost"))
        seen["check"] = g.controller._management_authority_check(context)
        seen["inside"] = seen["check"]()
        return {"state": "closed"}

    monkeypatch.setattr(g.controller, "operator_session", operator_session)
    await g.service.handle("computer.status", {})
    assert seen["outside"] is None
    assert seen["inside"] is True
    # The owner's authority ends: the captured recheck now refuses.
    monkeypatch.setattr(g.authority, "accepts", lambda _context: False)
    assert seen["check"]() is False


@pytest.mark.asyncio
async def test_a_closed_service_refuses_the_probe(management_graph, monkeypatch):
    g = management_graph
    await g.service.start()
    seen = {}

    async def operator_session(context, operation, **params):
        seen["check"] = g.controller._management_authority_check(context)
        return {"state": "closed"}

    monkeypatch.setattr(g.controller, "operator_session", operator_session)
    await g.service.handle("computer.status", {})
    assert seen["check"]() is True
    g.service._closed = True
    assert seen["check"]() is False


@pytest.mark.asyncio
async def test_a_wrong_generation_never_runs_the_probe(management_graph, monkeypatch):
    g = management_graph
    await g.service.start()
    grant, helper, live = stuck_live_session(g)
    stop = closing_stop(g, live)
    monkeypatch.setattr(g.controller, "_stop", stop)
    with pytest.raises(MethodError) as caught:
        await g.service.handle("computer.reconcile", {"session_id": grant.session_id,
                                                      "generation": grant.generation + 1})
    assert caught.value.code == "stale_generation"
    helper.assert_not_awaited()
    stop.assert_not_awaited()
