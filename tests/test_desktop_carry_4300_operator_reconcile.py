"""Odin 4.27.4's operator reconcile route through Desktop's owner management (#755).

Desktop's owner is the host operator (D17), so the explicit "ACKNOWLEDGE UNVERIFIED
CLEANUP" route reaches the controller as a ManagementContext. These cases cover its
refusals and outcomes on Desktop's path: another host, a stale generation, a wrong
acknowledgment, a live task that is not quarantined, a closed task without a local release
fence, and a quarantined attached task whose recorded processes are inspected (attestation
or unknown). Inert backends, no native input.
"""

from types import SimpleNamespace

import pytest

from src.computer.models import ComputerError, ManagementContext, RequestContext
from src.desktop.management import MethodError
from src.web import computer_binding as web_binding
from tests.test_desktop_computer_binding import management_graph as binding_management_graph
from tests.test_desktop_computer_binding import stranded

management_graph = binding_management_graph  # real owner management, inert computer store


def ack(session_id):
    return f"ACKNOWLEDGE UNVERIFIED CLEANUP {session_id}"


def attached(g):
    """A retained quarantined attached (existing-session) task with recorded processes."""
    context = RequestContext(g.owner.owner_id, "retained-conversation", "retained-turn",
                             "localhost")
    grant = g.store.create_session(context, "drawing", environment="existing_session")
    g.store.record_runtime(grant, dict(
        version=1, session_id=grant.session_id,
        boot_id="12345678-1234-1234-1234-123456789abc", launch_pending=False,
        kind="processes", no_persistent_devices=True, input_was_enabled=False, processes=[]))
    g.store.recover()
    return g.store.get_session(grant.session_id)


@pytest.mark.asyncio
async def test_a_task_on_another_host_is_not_found(management_graph):
    g = management_graph
    await g.service.start()
    foreign = stranded(g, host="different-host")
    with pytest.raises(MethodError) as caught:
        await g.service.handle("computer.operator_reconcile", {
            "session_id": foreign.session_id, "generation": foreign.generation,
            "acknowledgment": ack(foreign.session_id)})
    assert caught.value.code == "not_found"
    assert g.store.get_session(foreign.session_id).state == "quarantined"
    g.backend.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("change,code", [
    ({"generation": 1}, "stale_generation"),
    ({"acknowledgment": "cleanup happened"}, "explicit_acknowledgment_required"),
])
async def test_a_stale_generation_or_a_wrong_acknowledgment_is_refused(management_graph,
                                                                       change, code):
    g = management_graph
    await g.service.start()
    grant = stranded(g)
    params = {"session_id": grant.session_id, "generation": grant.generation,
              "acknowledgment": ack(grant.session_id)}
    if "generation" in change:
        params["generation"] = grant.generation + change["generation"]
    else:
        params.update(change)
    with pytest.raises(MethodError) as caught:
        await g.service.handle("computer.operator_reconcile", params)
    assert caught.value.code == code
    assert g.store.get_session(grant.session_id).state == "quarantined"
    g.backend.assert_not_called()


@pytest.mark.asyncio
async def test_a_closed_task_without_a_local_release_fence_is_refused(management_graph):
    g = management_graph
    await g.service.start()
    grant = stranded(g)
    closed = g.store.set_state(grant.session_id, "closed", revoke=True)
    # A closed task resolves only a pending local-release fence; this one has none.
    with pytest.raises(MethodError) as caught:
        await g.service.handle("computer.operator_reconcile", {
            "session_id": closed.session_id, "generation": closed.generation,
            "acknowledgment": ack(closed.session_id)})
    assert caught.value.code == "recovery_unavailable"
    assert g.store.get_session(closed.session_id).state == "closed"
    g.backend.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("inspection,state,status", [
    ({"status": "attestation_eligible"}, "closed", "operator_acknowledged_unverified"),
    ({"status": "unknown", "reason": "inspection_unavailable"}, "quarantined", "unknown"),
])
async def test_a_quarantined_attached_task_records_only_what_inspection_proves(
        management_graph, monkeypatch, inspection, state, status):
    from src.computer.runtime import recovery

    g = management_graph
    await g.service.start()
    grant = attached(g)
    seen = []

    async def inspect(descriptor):
        seen.append(descriptor["session_id"])
        return dict(inspection)

    monkeypatch.setattr(recovery, "verify_reconciliation_prerequisites", inspect)
    result = await g.service.handle("computer.operator_reconcile", {
        "session_id": grant.session_id, "generation": grant.generation,
        "acknowledgment": ack(grant.session_id)})
    assert seen == [grant.session_id]
    assert result["session"]["state"] == state
    assert result["session"]["recovery"]["status"] == status
    # Never input or replay authority, and no graphics were started.
    assert result["session"]["input_supported"] is False
    g.backend.assert_not_called()


@pytest.mark.asyncio
async def test_a_live_task_that_is_not_quarantined_is_not_reconciled(tmp_path):
    from tests.test_computer_x11_recovery_controller import setup

    async with setup(tmp_path) as (controller, backend, ctx, action):
        sid = action["session_id"]
        grant = controller.store.get_session(sid)
        owner = ManagementContext(ctx.owner_id, ctx.host_id)
        # The owner's management reaches the live route, which reconciles only a
        # quarantined attached task: an active one keeps running untouched.
        with pytest.raises(ComputerError, match="recovery_unavailable"):
            await controller.operator_reconcile(owner, sid, grant.generation, ack(sid))
        assert controller.store.get_session(sid).state == "active"
        assert sid in controller._live


def test_the_web_operator_stub_grants_nothing():
    # Desktop has no WebUI operator: its stub never authorizes a context and offers
    # no browser-session recheck, so a WebUI operator path cannot persist anything.
    context = SimpleNamespace(surface="webui", turn_id="web-operator")
    assert web_binding.operator_context_authorized(context) is False
    assert web_binding.operator_authority_check(context) is None
