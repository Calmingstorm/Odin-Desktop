"""Odin 4.41.0's tests/test_hyprland_released_effect_guidance.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

from src.computer.error_guidance import failure_guidance


def test_confirmed_release_unknown_effect_reconciles_without_replay():
    result = failure_guidance({
        "status": "interrupted", "reason": "effect_unknown_reconcile_no_replay",
        "execution": {"injected": True, "sent": True, "released": True},
        "verification": {"status": "unavailable",
                         "next_action": "start_fresh_session_and_reconcile"},
    })
    assert result["recoverable"] is True
    assert result["next_action"] == "start_fresh_session_and_reconcile"
    assert result["replay_permitted"] is False
    assert result["status"] == "interrupted"
    assert "Start a fresh authorized session" in result["instruction"]
    assert "Do not use the closed binding or replay" in result["instruction"]
