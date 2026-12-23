"""Odin 4.41.0's tests/test_computer_r19_effect_controller.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

import pytest

from tests.test_computer_actions_r4 import persisted_receipt
from tests.test_computer_keyboard_grounding_r6 import fixture
from tests.test_desktop_odin_4410_computer_actions_r4 import assert_drag_raster_verified


@pytest.mark.parametrize("operation", ["polyline", "drag"])
async def test_stroke_never_durably_settles_as_semantically_verified(
    tmp_path, monkeypatch, operation
):
    async with fixture(tmp_path, monkeypatch) as (controller, context, action, _state, calls):
        action.update(operation=operation, points=[[2, 2], [15, 5]], duration=0.1)
        finish = controller.store.finish_action
        statuses = []

        def settle(*args):
            statuses.append(args[-1]["status"])
            return finish(*args)

        monkeypatch.setattr(controller.store, "finish_action", settle)
        result = await controller.act(context, action)
        if operation == "drag":
            assert_drag_raster_verified(result, path_changed=False)
            assert statuses == ["verified"]
        else:
            assert result["status"] == "executed"
            assert statuses == ["executed"]
        assert result["verification"]["semantic_mark_verified"] is False
        assert "path_evidence" in result["verification"]
        assert "next_observation" in result
        replay = await controller.act(context, action)
        assert replay == persisted_receipt(result)
        assert len(calls) == len(statuses) == 1
