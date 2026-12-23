"""Odin 4.41.0's tests/test_computer_profile_hooks_r7.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

import pytest

from tests.test_computer_keyboard_grounding_r6 import fixture, raster
from tests.test_desktop_odin_4410_computer_actions_r4 import assert_drag_raster_verified


@pytest.mark.parametrize(
    "operation,fields",
    [
        ("click", {"x": 2, "y": 2}),
        ("drag", {"points": [[2, 2], [3, 3]], "duration": 0.1}),
        ("key", {"key": "ctrl+o"}),
        ("key", {"key": "ctrl+n"}),
    ],
)
async def test_controller_ignores_historical_profile_for_ordinary_actions(
    tmp_path, monkeypatch, operation, fields
):
    async with fixture(tmp_path, monkeypatch) as (c, ctx, action, state, calls):
        c.store.db.execute("UPDATE sessions SET app='writer'")
        state["image"] = raster(0)
        action.update(operation=operation, **fields)
        receipt = await c.act(ctx, action)
        if operation == "drag":
            # The fixture changes (5, 5), not the requested (2, 2)-(3, 3) path.
            assert_drag_raster_verified(receipt, path_changed=False)
            assert receipt["verification"]["path_evidence"]["outside_path_changed_pixels"] == 1
        else:
            assert receipt["status"] == "verified"
        assert len(calls) == 1
        assert c.store.db.execute("SELECT count(*) FROM receipts").fetchone()[0] == 1
        status = await c.session(ctx, {"operation": "status", "session_id": action["session_id"]})
        assert status["app"] is None and "application_profile" not in status
