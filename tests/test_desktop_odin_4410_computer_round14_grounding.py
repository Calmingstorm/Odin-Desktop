"""Odin 4.41.0's tests/test_computer_round14_grounding.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

from io import BytesIO

import pytest
from PIL import Image, ImageDraw

from tests.test_computer_actions_r4 import assert_stroke_requires_inspection, persisted_receipt
from tests.test_computer_keyboard_grounding_r6 import fixture
from tests.test_desktop_odin_4410_computer_actions_r4 import assert_drag_raster_verified


def raster(rect=None, *, color="black", size=(160, 100)):
    image = Image.new("RGB", size, "white")
    if rect:
        ImageDraw.Draw(image).rectangle(rect, fill=color)
    stream = BytesIO()
    image.save(stream, "PNG")
    return stream.getvalue()


@pytest.mark.parametrize("operation", ["drag", "polyline"])
async def test_stroke_checks_start_once_and_allows_its_own_canvas_changes(
    tmp_path, monkeypatch, operation
):
    from src.computer import grounding

    checked = []
    original_check = grounding.pointer_target_stable

    def check(before, after, x, y):
        checked.append((x, y))
        return original_check(before, after, x, y)

    monkeypatch.setattr(grounding, "pointer_target_stable", check)
    async with fixture(tmp_path, monkeypatch) as (controller, ctx, action, state, calls):
        action.update(operation=operation, points=[[2, 2], [10, 7], [15, 8]], duration=0.2)
        backend = controller._live[action["session_id"]].backend
        original_inject = backend._input_worker

        async def draw(request):
            receipt = await original_inject(request)
            # The stroke changes far more than the anchor's tolerance. This is
            # post-press evidence, not a reason to cancel or reject the drawing.
            state["image"] = raster(size=(20, 10))
            return receipt

        monkeypatch.setattr(backend, "_input_worker", draw)
        result = await controller.act(ctx, action)
        if operation == "drag":
            assert_drag_raster_verified(result, path_changed=True)
        else:
            assert_stroke_requires_inspection(result, path_changed=True)
        assert checked == [(2, 2)]
        assert calls[0]["action"]["type"] == "polyline"
        assert calls[0]["action"]["points"] == [[105, 205], [121, 215], [131, 217]]
        assert controller.store.get_session(action["session_id"]).state == "active"
        assert result["next_observation"]["image_bytes"]
        assert await controller.act(ctx, action) == persisted_receipt(result)
        assert len(calls) == 1 and checked == [(2, 2)]
