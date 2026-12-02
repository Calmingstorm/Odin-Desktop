"""Fault-injected controller and real SQLite recovery integration."""
import asyncio
from types import SimpleNamespace

import pytest

from src.computer.controller import ComputerController
from src.computer.models import BackendCapabilities, LiveSession, RequestContext
from src.computer.runtime.hyprland_recovery import HyprlandRecoveryResult
from src.computer.store import ComputerStore
from src.computer.task_context import TaskContext
from tests.test_hyprland_store_campaign import identity


def binding():
    return {"output_name": "DP-1", "source_id": "source-old",
            "application_identity": identity(), "window_id": "window-1",
            "plugin_epoch": "plugin-1", "compositor_digest": "compositor-1"}


def owner_descriptor():
    return {"version": 1, "owner": {
        "instance_id": "instance", "plugin_epoch": "plugin", "ledger_id": "ledger",
        "guardian_pid": 42, "guardian_uid": 1000, "guardian_start_ticks": "1",
        "recovery_pid": 43, "recovery_uid": 1000, "recovery_start_ticks": "2"},
        "compositor": {"digest": "digest", "pid": 40, "uid": 1000,
                       "start_ticks": 1, "boot_id": "boot"}}


def evidence(*, released=True, retired=True):
    return {"released": released, "release_ack": released, "unknown_release": not released,
            "resources_retired": retired, "guardian_process_reaped": retired,
            "scope_connection_closed": retired, "retirement_basis": "native_owner_retired"}


@pytest.fixture
def rig(tmp_path):
    store = ComputerStore(tmp_path / "db", tmp_path / "evidence")
    context = RequestContext("owner", "channel", "turn", "host")
    controller = ComputerController(store, None, lambda _: True, enabled=True)
    grant = store.create_session(context, platform="wayland", environment="existing_session",
                                 backend="hyprland")
    capabilities = BackendCapabilities(platform="wayland", environment="existing_session",
                                       backend="hyprland")
    backend = SimpleNamespace(capabilities=capabilities, hyprland_handoff_binding=binding())
    live = LiveSession(backend, controller.monotonic() + 100,
                       capabilities=capabilities, task_context=TaskContext(hints={"goal": "draw"}))
    controller._live[grant.session_id] = live
    controller._hyprland_contexts[grant.session_id] = context
    controller._record_hyprland_start_grant(grant, live)
    grant = store.set_state(grant.session_id, "active")
    store.record_hyprland_owner(grant, owner_descriptor())
    committed, aborted = [], []
    backend.commit_native_recovery = lambda **kwargs: committed.append(kwargs)
    backend.abort_native_recovery = lambda: aborted.append(True)
    yield controller, store, context, grant, live, committed, aborted
    store.close()


def install(rig, *, state="ready_for_replan", cleanup=None, changed=None):
    _, store, _, grant, live, _, _ = rig
    fresh = {**binding(), "source_id": "source-new", **(changed or {})}

    async def recover(*, consent_generation, command_id):
        pending = store.get_recovery_pending(grant.session_id)
        assert pending.old_grant["recovery_command_id"] == command_id
        assert live.revoked and not live.observations
        assert consent_generation > grant.consent_generation
        return HyprlandRecoveryResult(state, fresh, cleanup or evidence(), "test")

    live.backend.recover_native_authority = recover


@pytest.mark.asyncio
async def test_public_start_fresh_target_restores_only_descriptive_task(rig, monkeypatch):
    controller, store, context, grant, live, _, _ = rig
    install(rig, state="fresh_target_required")
    await controller._quarantine_hyprland(grant, live, phase="native_continuity_lost")
    current = store.get_session(grant.session_id)
    backend = SimpleNamespace(capabilities=live.capabilities, input_supported=False,
                              hyprland_handoff_binding=binding())

    async def start(sid, **kwargs):
        assert kwargs["selection"] == {"target_id": "native-fresh", "output_id": "output",
                                       "candidate_epoch": 2}
        backend.recovery_identity_callback(owner_descriptor())

    async def capture(*args, **kwargs):
        return None, None

    backend.start = start
    controller.backend_factory = lambda _: backend
    monkeypatch.setattr(controller, "_capture", capture)
    controller._selection_bindings["fresh"] = {
        "owner_id": context.owner_id, "host_id": context.host_id, "turn_id": context.turn_id,
        "channel_id": context.channel_id, "surface": context.surface,
        "expires_at": controller.monotonic() + 30, "native_epoch": 2,
        "targets": {"selected": {"native_target_id": "native-fresh", "output_id": "output"}}}
    result = await controller.session(context, {
        "operation": "start", "target_id": "selected", "candidate_epoch": "fresh",
        "recovery_session_id": grant.session_id, "recovery_generation": current.generation})
    assert result["state"] == "active" and result["session_id"] != grant.session_id
    new_live = controller._live[result["session_id"]]
    assert new_live.task_context.hints == {"goal": "draw"}
    assert new_live.task_context.target == {} and new_live.task_context.application == {}
    timer = controller._watchdogs.pop(result["session_id"])
    timer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await timer
    store._validate_current_schema()


