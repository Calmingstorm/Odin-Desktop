"""Odin 4.41.0's tests/test_computer_clean_interruption_recovery.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

from src.computer.effects import execution_receipt
from src.computer.error_guidance import failure_guidance


def receipt(**updates):
    return {
        "status": "interrupted",
        "reason": "hyprland_dispatch_interrupted_after_release",
        "released": True,
        "injected": True,
        "diagnostics": {"phase": "release", "steps_planned": 36, "steps_completed": 2},
        **updates,
    }


def test_normalized_clean_interruption_requests_fresh_observation():
    result = failure_guidance(execution_receipt(receipt(), {"status": "unknown"}))
    assert result["status"] == "interrupted"
    assert result["reason"] == "hyprland_dispatch_interrupted_after_release"
    assert result["execution"]["released"] is True
    assert result["next_action"] == "observe_and_reconcile"
    assert result["recoverable"] is True
    assert result["terminal"] is False
    assert result["replay_permitted"] is False
    assert "Do not replay the previous action" in result["instruction"]
    assert "fresh observation and binding" in result["instruction"]
