"""Odin 4.27.0-4.27.4's host-admin operator cases (#749, #755) in Desktop form.

Odin's tests drive the WebUI host operator: a webui RequestContext with the
``web-operator`` turn id. Desktop has no WebUI. Its operator is the profile owner's
management context (owner = admin, D17), so the same cases run here with
ManagementContext and the same expectations. Odin's observe/export selection case
does not apply: Desktop's owner management has no observe or export method.
"""

from __future__ import annotations

import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.computer.controller import ComputerController
from src.computer.models import ComputerError, ManagementContext, RequestContext
from src.computer.runtime import recovery
from src.computer.store import ComputerStore

BOOT = "12345678-1234-1234-1234-123456789abc"


def context(owner="admin"):
    return ManagementContext(owner, "localhost")


def descriptor(sid, pending=True):
    return dict(version=1, session_id=sid, boot_id=BOOT, kind="processes",
                launch_pending=pending, processes=[{"pid": 90000, "start_ticks": 100}],
                no_persistent_devices=False, input_was_enabled=True)


def acknowledgment(grant):
    return f"ACKNOWLEDGE UNVERIFIED CLEANUP {grant.session_id}"


@pytest.fixture
def rig(tmp_path):
    """Odin's r18 rig: a quarantined session someone else started, uncertain input."""
    store = ComputerStore(tmp_path / "state.db", tmp_path / "evidence")
    started = RequestContext("foreign-owner", "retained-conversation", "retained-turn",
                             "localhost")
    grant = store.create_session(started, environment="existing_session")
    store.record_runtime(grant, descriptor(grant.session_id))
    grant = store.set_state(grant.session_id, "active")
    store.begin_action(grant, "uncertain-input", "payload", 10)
    store.record_cleanup(grant.session_id, {
        "stopped": False, "released": False, "applications_preserved": True,
        "owned_devices": "retained_inactive"}, clean=False)
    controller = ComputerController(store, None, lambda _: True, enabled=False)
    controller.management_authority_check = lambda _context: (lambda: True)
    yield store, controller, store.get_session(grant.session_id)
    store.close()


@pytest.mark.asyncio
async def test_owner_management_gets_the_full_view_of_a_foreign_session_and_acknowledges_it(
        rig, monkeypatch):
    """Odin's r18 case (Aaron 2026-11-01: any admin gets control and access)."""
    store, controller, grant = rig
    result = await controller.operator_session(context(), "status")
    assert result["session_id"] == grant.session_id
    assert result["generation"] == grant.generation
    assert result["state"] == "quarantined"
    assert "lifecycle_only" not in result
    assert set(controller._public_session(grant)) <= set(result)
    assert result["owner_id"] == result["sessions"][0]["owner_id"] == "foreign-owner"
    assert BOOT not in str(result)
    monkeypatch.setattr(recovery, "verify_absence", AsyncMock(return_value={
        "status": "unknown", "reason": "not_inspected"}))
    recovered = await controller.reconcile_recovery(context(), grant.session_id, grant.generation)
    assert recovered["state"] == "quarantined" and "lifecycle_only" not in recovered
    store.db.execute("DELETE FROM session_runtime WHERE session_id=?", (grant.session_id,))
    grant = store.get_session(grant.session_id)
    acknowledged = await controller.acknowledge_legacy_recovery(
        context(), grant.session_id, grant.generation, acknowledgment(grant))
    assert acknowledged["state"] == "closed"
    assert store.recovery_status(grant.session_id)["status"] == "operator_acknowledged_unverified"
    # A model turn is not the management surface: it reaches only its own sessions.
    model = RequestContext("admin", "conversation", "model-turn", "localhost")
    with pytest.raises(ComputerError, match="operator_surface_required|foreground_only"):
        await controller.acknowledge_legacy_recovery(
            model, grant.session_id, grant.generation, acknowledgment(grant))


@pytest.mark.asyncio
async def test_cross_owner_status_select_and_stop_preserve_actor(rig, monkeypatch):
    store, controller, grant = rig
    checked = []
    controller.authorize = lambda ctx: checked.append(ctx.owner_id) or True
    result = await controller.operator_session(context(), "status", session_id=grant.session_id)
    assert result["owner_id"] == "foreign-owner"
    assert result.get("input_supported") is not True
    assert result["sessions"][0]["session_id"] == grant.session_id
    stop = AsyncMock()
    monkeypatch.setattr(controller, "_stop", stop)
    await controller.operator_session(context(), "stop", session_id=grant.session_id,
                                      generation=grant.generation)
    stop.assert_awaited_once_with(grant.session_id, "cancelled")
    assert set(checked) == {"admin"}
    with pytest.raises(ComputerError, match="stale_generation"):
        await controller.operator_session(context(), "stop", session_id=grant.session_id,
                                          generation=grant.generation + 1)
    controller.enabled = True
    # The owner's Pause reaches a session someone else started; this quarantined
    # one is already revoked.
    with pytest.raises(ComputerError, match="grant_revoked"):
        await controller.operator_session(context(), "pause", session_id=grant.session_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("proof", [True, False, "idle"])
async def test_live_reconcile_requires_exact_proof_never_generic_idle(rig, monkeypatch, proof):
    store, controller, grant = rig
    receipt = store.receipt(grant.session_id, "uncertain-input", "payload")
    runtime = store.runtime_descriptor(grant.session_id)
    helper = AsyncMock(return_value={
        "reconciled": proof, "proof_scope": "recorded_synthetic_devices_only",
        "physical_release_proven": False})
    live = SimpleNamespace(backend=SimpleNamespace(reconcile_owned_cleanup=helper),
                           capabilities=None, observations={}, revoked=False)
    controller._live[grant.session_id] = live

    async def stopped(sid, state):
        assert live.revoked is True
        store.set_state(sid, state)

    stop = AsyncMock(side_effect=stopped)
    monkeypatch.setattr(controller, "_stop", stop)
    result = await controller.reconcile_recovery(context(), grant.session_id, grant.generation)
    assert helper.await_count == 1
    assert stop.await_count == int(proof is True)
    assert result["state"] == ("closed" if proof is True else "quarantined")
    assert store.receipt(grant.session_id, "uncertain-input", "payload") == receipt
    assert store.runtime_descriptor(grant.session_id) == runtime


@pytest.mark.asyncio
async def test_live_reconcile_auth_revocation_stops_cleanup_continuation(rig, monkeypatch):
    _, controller, grant = rig
    allowed = True

    async def recover():
        nonlocal allowed
        allowed = False
        return {"reconciled": True, "proof_scope": "recorded_synthetic_devices_only",
                "physical_release_proven": False}

    controller.authorize = lambda _: allowed
    controller._live[grant.session_id] = SimpleNamespace(
        backend=SimpleNamespace(reconcile_owned_cleanup=recover), capabilities=None,
        observations={}, revoked=False)
    stop = AsyncMock()
    monkeypatch.setattr(controller, "_stop", stop)
    with pytest.raises(ComputerError, match="not_found"):
        await controller.reconcile_recovery(context(), grant.session_id, grant.generation)
    stop.assert_not_awaited()


def _real_backend(store, grant):
    from tests.test_computer_x11_live_reconcile_proof import IDENTITY, backend

    b = backend()
    b._runtime_descriptor = store.runtime_descriptor(grant.session_id)
    b._runtime_descriptor["launch_pending"] = False
    store.record_reconciliation_runtime(grant, b._runtime_descriptor)
    b._shared_cleanup_identity = copy.deepcopy(IDENTITY)

    def original(_):
        pytest.fail("ordinary revoked runtime callback must not run")

    b.runtime_identity_callback = original

    async def query(expected):
        b._record_spawn()
        b._record_spawn(identity={"pid": 90001, "start_ticks": 200})
        return {"ok": True, "all_up": True, "device_identity": expected,
                "proof_scope": "recorded_synthetic_devices_only",
                "physical_release_proven": False}

    b._query_shared_all_up = query
    return b, original


@pytest.mark.asyncio
async def test_real_backend_probe_persists_only_exact_fenced_runtime(rig):
    """Real backend/controller, fake native query and fake process identities."""
    store, controller, grant = rig
    b, original = _real_backend(store, grant)
    controller._live[grant.session_id] = SimpleNamespace(
        backend=b, capabilities=b.capabilities, observations={}, revoked=False)
    result = await controller.reconcile_recovery(context(), grant.session_id, grant.generation)
    assert result["state"] == "closed"
    assert store.cleanup(grant.session_id)["complete"] is True
    assert result["cleanup"]["release_proof_scope"] == "recorded_synthetic_devices_only"
    assert result["cleanup"]["physical_release_proven"] is False
    assert b._release_failed is True
    assert b.runtime_identity_callback is original
    assert store.runtime_descriptor(grant.session_id)["processes"][-1] == {
        "pid": 90001, "start_ticks": 200}


@pytest.mark.asyncio
async def test_without_the_owner_authority_check_the_probe_never_persists(rig):
    """Desktop: no management recheck means the cleanup runtime is never recorded."""
    store, controller, grant = rig
    del controller.management_authority_check
    b, original = _real_backend(store, grant)
    before = store.runtime_descriptor(grant.session_id)
    controller._live[grant.session_id] = SimpleNamespace(
        backend=b, capabilities=b.capabilities, observations={}, revoked=False)
    # The runtime fence refuses inside the probe, so the backend reports no proof.
    result = await controller.reconcile_recovery(context(), grant.session_id, grant.generation)
    assert result["state"] == "quarantined"
    assert store.runtime_descriptor(grant.session_id) == before
    assert store.get_session(grant.session_id).state == "quarantined"
    assert b.runtime_identity_callback is original


@pytest.mark.asyncio
async def test_owner_authority_revoked_during_the_probe_refuses_the_runtime(rig):
    store, controller, grant = rig
    current = {"ok": True}
    controller.management_authority_check = lambda _context: (lambda: current["ok"])
    b, original = _real_backend(store, grant)
    probe = b._query_shared_all_up

    async def revoked_then_query(expected):
        current["ok"] = False
        return await probe(expected)

    b._query_shared_all_up = revoked_then_query
    before = store.runtime_descriptor(grant.session_id)
    controller._live[grant.session_id] = SimpleNamespace(
        backend=b, capabilities=b.capabilities, observations={}, revoked=False)
    result = await controller.reconcile_recovery(context(), grant.session_id, grant.generation)
    assert result["state"] == "quarantined"
    assert store.runtime_descriptor(grant.session_id) == before
    assert store.get_session(grant.session_id).state == "quarantined"
    assert b.runtime_identity_callback is original


@pytest.mark.asyncio
async def test_other_hosts_stay_out_of_reach(rig):
    store, controller, grant = rig
    with pytest.raises(ComputerError, match="not_found"):
        await controller.reconcile_recovery(ManagementContext("admin", "other-host"),
                                            grant.session_id, grant.generation)
    with pytest.raises(ComputerError, match="not_found"):
        await controller.operator_session(ManagementContext("admin", "other-host"), "status")


# Odin's tests/test_computer_seamless_coverage.py operator cases, owner-management form.

@pytest.mark.asyncio
async def test_operator_boundaries_refuse_before_any_cleanup(tmp_path):
    from dataclasses import replace

    from tests.test_computer_x11_recovery_controller import setup

    async with setup(tmp_path) as (controller, backend, ctx, action):
        grant = controller.store.get_session(action["session_id"])
        owner = ManagementContext(ctx.owner_id, ctx.host_id)
        with pytest.raises(ComputerError, match="not_found"):
            controller._operator_grant(owner, session_id="another-session")
        # A model turn is not the management surface.
        with pytest.raises(ComputerError, match="operator_surface_required"):
            await controller._operator_reconcile_live(ctx, grant)
        with pytest.raises(ComputerError, match="stale_generation"):
            await controller._operator_reconcile_live(
                owner, replace(grant, generation=grant.generation + 1))
        assert controller.store.get_session(action["session_id"]).state == "active"


@pytest.mark.asyncio
async def test_reconcile_after_local_close_without_a_fence_refuses(tmp_path):
    from tests.test_computer_x11_recovery_controller import setup

    async with setup(tmp_path) as (controller, backend, ctx, action):
        sid = action["session_id"]
        await controller._stop(sid, "closed")
        assert sid not in controller._live
        grant = controller.store.get_session(sid)
        # A closed task resolves only a pending local-release fence; none exists.
        with pytest.raises(ComputerError, match="recovery_unavailable"):
            await controller.reconcile_recovery(
                ManagementContext(ctx.owner_id, ctx.host_id), sid, grant.generation)
        assert controller.store.get_session(sid).state == "closed"


@pytest.mark.asyncio
async def test_reconcile_refuses_a_cancelled_session(tmp_path):
    from tests.test_computer_x11_recovery_controller import setup

    async with setup(tmp_path) as (controller, backend, ctx, action):
        sid = action["session_id"]
        await controller._stop(sid, "cancelled")
        grant = controller.store.get_session(sid)
        owner = ManagementContext(ctx.owner_id, ctx.host_id)
        with pytest.raises(ComputerError, match="not_found"):
            await controller.reconcile_recovery(
                ManagementContext(ctx.owner_id, "another-host"), sid, grant.generation)
        with pytest.raises(ComputerError, match="stale_generation"):
            await controller.reconcile_recovery(owner, sid, grant.generation + 1)
        with pytest.raises(ComputerError, match="recovery_unavailable"):
            await controller.reconcile_recovery(owner, sid, grant.generation)
