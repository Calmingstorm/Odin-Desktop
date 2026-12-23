"""Odin 4.41.0's tests/test_hyprland_start_error_preservation.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.computer.controller import ComputerController
from src.computer.models import BackendCapabilities, ComputerError, RequestContext
from src.computer.runtime.hyprland_scope import HyprlandScopeFailure
from src.computer.store import ComputerStore
from tests.test_hyprland_recovery_controller import binding


@pytest.fixture
def rig(tmp_path):
    store = ComputerStore(tmp_path / "db", tmp_path / "evidence")
    backend = SimpleNamespace(
        capabilities=BackendCapabilities(platform="wayland", environment="existing_session",
                                         backend="hyprland"),
        input_supported=False, start=AsyncMock(), hyprland_handoff_binding=binding())
    controller = ComputerController(store, lambda _: backend, lambda _: True, enabled=True)
    controller._prepare_runtime = lambda *args: None
    controller._capture = AsyncMock()
    controller._deadline = AsyncMock()

    async def stop(sid, state):
        controller._fence(sid)
        store.set_state(sid, state)
    controller._stop = AsyncMock(side_effect=stop)
    yield controller, store, backend, RequestContext("owner", "channel", "turn", "host")
    store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    ComputerError("hyprland_capture_settle_budget_exhausted: PRIVATE_OWNER_SECRET"),
    HyprlandScopeFailure("hyprland_snapshot_capacity: PRIVATE_OWNER_SECRET"),
    ComputerError("hyprland_fresh_observation_required"),
    ComputerError("hyprland_capture_scope_changed"),
    ComputerError("hyprland_scope_unknown_locked_or_stale"),
    ComputerError("human_focus_changed"),
])
async def test_classified_capture_retains_active_without_observations(rig, error, caplog):
    controller, _, _, context = rig

    async def capture(grant, *, window_map):
        assert window_map is True
        controller._live[grant.session_id].observations["stale"] = object()
        controller._delivered_observations[grant.session_id] = object()
        raise error
    controller._capture.side_effect = capture
    result = await controller.session(context, {"operation": "start"})
    sid = result["session_id"]
    assert result["state"] == "active"
    assert result["start_phase"] == "initial_capture"
    assert result["next_action"] == "observe_fresh" and result["observation_required"]
    assert not controller._live[sid].observations
    assert sid not in controller._delivered_observations
    controller._stop.assert_not_awaited()
    assert "PRIVATE_OWNER_SECRET" not in str(result) + caplog.text
    assert "phase=initial_capture" in caplog.text


@pytest.mark.asyncio
async def test_revoked_transient_does_not_retain_attachment(rig):
    controller, _, _, context = rig
    async def capture(grant, *, window_map):
        assert window_map is True
        controller._fence(grant.session_id)
        raise ComputerError("hyprland_fresh_observation_required")
    controller._capture.side_effect = capture
    with pytest.raises(ComputerError, match="start_phase=initial_capture"):
        await controller.session(context, {"operation": "start"})
    controller._stop.assert_awaited_once()
