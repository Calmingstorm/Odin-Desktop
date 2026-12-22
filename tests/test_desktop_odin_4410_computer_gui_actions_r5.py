"""Odin 4.41.0's tests/test_computer_gui_actions_r5.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

import pytest

from tests.test_computer_actions_r4 import (
    assert_stroke_requires_inspection,
    persisted_receipt,
    setup,
)
from tests.test_desktop_odin_4410_computer_actions_r4 import assert_drag_raster_verified


def changed(payload, *, binding=True, change=True):
    return {
        "status": "verified",
        "injected": True,
        "released": True,
        "postcondition": {
            "type": "visual_change",
            "method": "raster_digest_after_release",
            "target_application_matches": binding,
            "actual": {"before_sha256": "a" * 64, "after_sha256": ("b" if change else "a") * 64},
            **{k: payload[k] for k in ("source_id", "source_revision", "consent_generation")},
        },
    }


@pytest.mark.parametrize(
    "operation,fields",
    [
        ("type", {"text": "harmless GUI note é 日本語"}),
        ("key", {"key": "super+F12"}),
        ("double_click", {"x": 1, "y": 1}),
        ("right_click", {"x": 1, "y": 1}),
        ("middle_click", {"x": 1, "y": 1}),
        ("scroll", {"x": 1, "y": 1, "direction": "left", "count": 20}),
        ("polyline", {"points": [[0, 0], [1, 1]], "duration": 0.1}),
        ("drag", {"points": [[0, 0], [1, 1]], "duration": 0.1}),
        ("click", {"x": 1, "y": 1}),
    ],
)
async def test_new_actions_pending_before_input_no_replay(tmp_path, operation, fields):
    async with setup(tmp_path) as (controller, backend, ctx, original):
        inp = {k: v for k, v in original.items() if k not in {"x", "y", "operation", "expect"}}
        inp.update(operation=operation, expect={"type": "visual_change"}, **fields)

        async def hook(payload):
            row = controller.store.db.execute("SELECT status FROM receipts").fetchone()
            assert row[0] == "pending"
            return changed(payload)

        backend.hook = hook
        result = await controller.act(ctx, inp)
        if operation == "drag":
            assert_drag_raster_verified(result)
        elif operation == "polyline":
            assert_stroke_requires_inspection(result)
        else:
            assert result["status"] == "verified"
            assert result["verification"]["scope"] == "raster_change_only"
        assert result["next_observation"]["image_bytes"]
        assert await controller.act(ctx, inp) == persisted_receipt(result)
        assert len(backend.calls) == 1
