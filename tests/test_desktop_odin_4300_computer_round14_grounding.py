"""Live-round regression pins. No real desktop, input or host privileges."""

from io import BytesIO

import pytest
from PIL import Image, ImageDraw

from src.computer.models import ComputerError
from tests.test_computer_keyboard_grounding_r6 import fixture


def raster(rect=None, *, color="black", size=(160, 100)):
    image = Image.new("RGB", size, "white")
    if rect:
        ImageDraw.Draw(image).rectangle(rect, fill=color)
    stream = BytesIO()
    image.save(stream, "PNG")
    return stream.getvalue()


@pytest.mark.parametrize("change", ["pixels", "focus"])
async def test_changed_target_and_focus_are_not_authorized(tmp_path, monkeypatch, change):
    async with fixture(tmp_path, monkeypatch) as (controller, ctx, action, state, calls):
        action.update(operation="click", x=2, y=2)
        if change == "pixels":
            state["image"] = raster(size=(20, 10))
        else:
            state["binding"]["window"] = 91
        await assert_changed_target_refused(controller, ctx, action, change)
        assert not calls


@pytest.mark.parametrize("operation", ["drag", "polyline"])
@pytest.mark.parametrize("change", ["pixels", "focus"])
async def test_stroke_still_refuses_changed_start_or_native_target_before_press(
    tmp_path, monkeypatch, operation, change
):
    async with fixture(tmp_path, monkeypatch) as (controller, ctx, action, state, calls):
        action.update(operation=operation, points=[[2, 2], [10, 7]], duration=0.2)
        if change == "pixels":
            state["image"] = raster(size=(20, 10))
        else:
            state["binding"]["window"] = 91
        await assert_changed_target_refused(controller, ctx, action, change)
        assert not calls


async def assert_changed_target_refused(controller, ctx, action, change):
    if change == "pixels":
        with pytest.raises(ComputerError, match="visual_target_changed"):
            await controller.act(ctx, action)
    else:
        # A different native window is never rebound: refuse with the view.
        result = await controller.act(ctx, action)
        assert result["status"] == "unavailable"
        assert result["reason"] == "x11_recovery_view_required"
        assert result["execution"] == {"injected": False, "sent": False, "released": True}
        assert result["verification"]["recoverable"] is True
        assert await controller.act(ctx, action) == {
            k: v for k, v in result.items() if k != "next_observation"
        }
