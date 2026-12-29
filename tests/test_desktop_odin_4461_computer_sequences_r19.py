"""Odin 4.46.1 keyboard refusal and replay cases with the retained controller rig."""

import pytest

from tests.test_computer_gui_actions_r5 import changed
from tests.test_computer_sequences_r19 import click, plan, rig


@pytest.mark.parametrize("sequence", [False, True])
async def test_missing_keyboard_library_survives_receipts_and_stops_plan(
    tmp_path, monkeypatch, sequence
):
    from src.computer.error_guidance import action_next_step, audit_outcome_code, failure_guidance

    reason = "libxkbcommon_x11_missing"
    async with rig(tmp_path, monkeypatch) as (c, b, ctx, binding, state):
        async def refuse(payload):
            if payload["type"] == "click":
                return changed(payload)
            return dict(status="unavailable", reason=reason, released=True, injected=False,
                        diagnostics=dict(phase="preflight", steps_completed=0))

        b.hook = refuse
        step = dict(operation="type", action_id="type", text="test",
                    expect={"type": "visual_change"})
        request = (plan(binding, click("first"), step, click("last")) if sequence
                   else {**binding, **step})
        result = await c.act(ctx, request)
        replay = await c.act(ctx, request)
        assert [p["type"] for p in b.calls] == (["click", "type"] if sequence else ["type"])
        for receipt in (result, replay):
            assert receipt["reason"] == reason
            assert audit_outcome_code(receipt, succeeded=False) == reason
            summary = failure_guidance(receipt, view_returned="next_observation" in receipt)
            assert summary["next_action"] == "install_keyboard_library"
            assert not summary["terminal"] and not summary["replay_permitted"]
            for advice in (summary["instruction"], action_next_step(summary)):
                assert "libxkbcommon-x11-0" in advice and "Debian" in advice and "Ubuntu" in advice
                assert "libxkbcommon-x11 " in advice and "observe" not in advice.lower()
            if sequence:
                _, refused, last = receipt["verification"]["steps"]
                assert last["reason"] == "sequence_not_dispatched"
                assert receipt["execution"]["completed_steps"] == 1
            else:
                refused = receipt
            assert refused["reason"] == reason and refused["status"] == "unavailable"
            assert refused["execution"]["injected"] is False and refused["execution"]["released"]


def test_keyboard_advice_never_masks_uncertain_input_or_other_mapping_errors():
    from src.computer.error_guidance import action_next_step, failure_guidance
    from src.computer.gui_actions import visual_receipt

    raw = dict(status="unavailable", injected=False, released=True)
    for reason in ("injected_keyboard_mapping_unavailable", "human_input_overlap", "private"):
        receipt = visual_receipt(dict(raw, reason=reason), None)
        assert receipt["reason"] == "backend_refused"
        assert "libxkbcommon" not in failure_guidance(receipt)["instruction"]
    bad = dict(raw, released=False, reason="libxkbcommon_x11_missing")
    assert visual_receipt(bad, None)["status"] == "unknown"
    summary = failure_guidance(bad)
    assert summary["terminal"] and "libxkbcommon" not in action_next_step(summary)
