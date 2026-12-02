"""Exercise independent effect contracts, not injected backend verdicts."""

import pytest

from src.computer.effects import (
    execution_receipt,
)
from src.computer.error_guidance import failure_guidance


def live_x11_dispatch_expiry(**updates):
    """Bounded shape retained from the 2026-09-16 X11 Krita tree stroke."""
    receipt = {
        "status": "unknown",
        "injected": True,
        "released": True,
        "reason": "input_dispatch_expired",
        "diagnostics": {
            "phase": "dispatch",
            "steps_planned": 35,
            "steps_completed": 1,
            "release": "confirmed",
            "reason": "input_dispatch_expired",
        },
        "overlap_uncertain": False,
        "shared_pointer": True,
        "shared_keyboard": True,
        "pointer": "shared",
        "keyboard_focus": "shared",
        "widget_focus": "shared_within_window",
        "persistent_input_devices": False,
        "owned_devices": "not_created",
        "applications_preserved": True,
    }
    receipt.update(updates)
    return receipt


def live_x11_pre_press_refusal(**updates):
    """Bounded shape of the 2026-11-01 Krita dropdown click: move sent, press refused."""
    reason = updates.pop("reason", "pointer_scope_changed")
    receipt = live_x11_dispatch_expiry(
        reason=reason,
        motion_only=True,
        diagnostics={"phase": "dispatch", "steps_planned": 3, "steps_completed": 1,
                     "release": "confirmed", "reason": reason},
    )
    receipt.update(updates)
    return receipt


@pytest.mark.parametrize("reason", [
    "pointer_scope_changed", "application_scope_changed",
    "application_scope_unavailable", "shared_pointer_changed",
])
def test_motion_only_pre_press_refusal_keeps_the_session(reason):
    result = failure_guidance(
        execution_receipt(live_x11_pre_press_refusal(reason=reason), {"status": "unknown"})
    )
    assert result["status"] == "interrupted"
    assert result["reason"] == "effect_unknown_reconcile_no_replay"
    assert result["execution"] == {"injected": True, "sent": True, "released": True}
    assert result["diagnostics"]["reason"] == reason
    assert result["terminal"] is False and result["recoverable"] is True
    assert result["next_action"] == "observe_and_reconcile"
    assert result["replay_permitted"] is False


@pytest.mark.parametrize("negative", [
    {"motion_only": False},  # a press, key or semantic step was handed over
    {"overlap_uncertain": True},  # a person's key or button overlapped
    {"released": False},
    {"held_input": True},
    {"reason": "input_device_identity_changed"},
])
def test_pre_press_refusal_without_motion_only_proof_stays_terminal(negative):
    result = failure_guidance(
        execution_receipt(live_x11_pre_press_refusal(**negative), {"status": "unknown"})
    )
    assert result["terminal"] is True
    assert result["next_action"] == "operator_intervention_required"


