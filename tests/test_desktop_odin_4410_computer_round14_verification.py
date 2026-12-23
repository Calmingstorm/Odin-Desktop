"""Odin 4.41.0's tests/test_computer_round14_verification.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""
# ruff: noqa: F811 - imported pytest fixtures.

import base64
import copy
from io import BytesIO
from unittest.mock import Mock

import pytest
from PIL import Image

from src.computer.integration import ComputerIntegration
from src.computer.render import render_frame
from src.computer.runtime import x11_app_scope
from src.computer.vision import FrameCrop, observation_image, plan_model_frames
from tests.test_computer_actions_r4 import persisted_receipt
from tests.test_computer_keyboard_grounding_r6 import fixture
from tests.test_computer_x11_app_scope_r5 import (
    Window,  # noqa: F401
    app,  # noqa: F401
)
from tests.test_computer_x11_attached_worker_r10_extra import request  # noqa: F401


@pytest.mark.parametrize("client_unmapped", [False, True], ids=["unviewable", "unmapped"])
async def test_window_gone_requires_client_unmap_not_ancestor_unmap_through_controller(
    tmp_path, monkeypatch, app, client_unmapped
):
    from Xlib import X

    display, checker, monitor = app
    async with fixture(tmp_path, monkeypatch) as (controller, ctx, action, state, calls):
        backend = controller._live[action["session_id"]].backend
        original_scope = copy.deepcopy(state["binding"])
        xid = original_scope["window"]
        display.owners[xid] = original_scope["process"]["pid"]
        display.target.id = xid
        display.windows[xid] = display.target
        frame = Window(display, 80, display.root)
        display.target.parent = frame
        monkeypatch.setattr(
            checker, "_topology",
            lambda *_: (original_scope["source_rect"], original_scope["topology"]),
        )
        monkeypatch.setattr(x11_app_scope, "_process_identity", lambda pid: {
            **original_scope["process"], "pid": pid,
        })
        read, inject = backend._read_worker, backend._input_worker
        assert checker.target_state(original_scope, monitor) == "present"

        async def capture(operation, **kwargs):
            reply = await read(operation, **kwargs)
            if (verify_scope := kwargs.get("verify_scope")) is not None:
                assert verify_scope == original_scope
                reply["prior_target_state"] = checker.target_state(verify_scope, monitor)
            return reply

        async def close(request):
            result = await inject(request)
            frame.viewable = X.IsUnmapped
            # Model the server's GetWindowAttributes reply for the exact client.
            display.target.viewable = X.IsUnmapped if client_unmapped else X.IsUnviewable
            display.focus = X.PointerRoot
            state["binding"].update(window=92, focus_window=92, focus_path=[92])
            return result

        monkeypatch.setattr(backend, "_read_worker", capture)
        monkeypatch.setattr(backend, "_input_worker", close)
        action.update(operation="key", key="alt+F4", expect={"type": "window_gone"})
        result = await controller.act(ctx, action)
        assert result["status"] == ("verified" if client_unmapped else "not_satisfied")
        assert result["verification"]["target_disappeared"] is client_unmapped
        assert result["verification"]["method"] == "native_window_state_after_release"
        assert result["execution"] == {"sent": True, "injected": True, "released": True}
        assert await controller.act(ctx, action) == persisted_receipt(result) and len(calls) == 1


@pytest.mark.parametrize(
    "mode", ["present", "unviewable", "unmapped", "destroyed", "replaced", "topology", "error"]
)
def test_prior_target_native_query_does_not_confuse_unfocused_with_gone(app, monkeypatch, mode):
    from Xlib import X, error

    display, checker, monitor = app
    expected = checker.snapshot(monitor)
    display.focus = 1  # No focused app is NOT evidence of destruction.
    if mode == "unmapped":
        display.target.viewable = X.IsUnmapped
    elif mode == "unviewable":
        display.target.viewable = X.IsUnviewable
    elif mode == "replaced":
        monkeypatch.setattr(x11_app_scope, "_process_identity", lambda _: {"pid": 9999})
    elif mode == "topology":
        display.monitors[0].crtcs = [99]
    elif mode in {"destroyed", "error"}:

        class Gone(error.BadWindow):
            def __init__(self):
                pass

        display.target.get_attributes = Mock(
            side_effect=Gone() if mode == "destroyed" else OSError("native failure")
        )
    if mode in {"topology", "error"}:
        with pytest.raises((OSError, x11_app_scope.ScopeFailure)):
            checker.target_state(expected, monitor)
    else:
        assert checker.target_state(expected, monitor) == mode


async def test_fresh_crop_survives_model_planning_and_maps_click_exactly(tmp_path, monkeypatch):
    # A one-frame limit forces a trim: the fresh crop must survive it alone.
    monkeypatch.setattr("src.computer.vision.MODEL_FRAME_LIMIT", 1)
    async with fixture(tmp_path, monkeypatch) as (controller, ctx, action, state, calls):
        backend = controller._live[action["session_id"]].backend
        original = controller._live[action["session_id"]].observations[action["observation_id"]]
        png, _ = controller.store.read_evidence(ctx, original.evidence_id)
        full = observation_image(png, original.frame_metadata)
        read = backend._read_worker
        source = original.source
        crops = []

        async def capture(operation, **kwargs):
            reply = await read(operation, **kwargs)
            if operation not in {"capture", "capture_map"}:
                return reply
            crops.append(kwargs.get("crop"))
            with Image.open(BytesIO(state["image"])) as image:
                pixels = image.resize((40, 20), Image.Resampling.NEAREST).tobytes()
            frame = render_frame(
                pixels,
                source,
                mode="RGB",
                observation_id="worker",
                session_id="worker",
                generation=1,
                captured_monotonic_ns=1,
                crop=FrameCrop(**kwargs["crop"]) if kwargs.get("crop") else None,
            )
            reply.update(
                width=frame.metadata.width,
                height=frame.metadata.height,
                resize_scale=frame.metadata.resize_scale,
                delivered_to_source=frame.metadata.delivered_to_source.public(),
                crop=(list(vars(frame.metadata.crop).values()) if frame.metadata.crop else None),
                image=base64.b64encode(frame.png).decode(),
            )
            return reply

        monkeypatch.setattr(backend, "_read_worker", capture)
        crop = {"x": 10, "y": 4, "width": 16, "height": 8}
        observed = await controller.observe(
            ctx, {"session_id": action["session_id"], "generation": 1, "crop": crop}
        )
        obs = controller._live[action["session_id"]].observations[observed["observation_id"]]
        await controller.validate_observation_delivery(ctx, obs.frame_metadata, obs.image_sha256)
        image = ComputerIntegration.output_image(observed)
        assert obs.observation_id != original.observation_id
        plan = plan_model_frames(
            [
                {"role": "user", "content": [full["__image_block__"]]},
                {"role": "user", "content": [image["__image_block__"]]},
            ]
        )
        assert plan.frame_count == 1 and plan.protected_message_indices == (1,)
        assert (
            plan.messages[1]["content"][0]["source"]["data"]
            == image["__image_block__"]["source"]["data"]
        )
        from types import SimpleNamespace

        from src.discord.tool_loop import ToolLoopRunner
        from tests.test_computer_native_vision_r5 import client

        turn = SimpleNamespace(messages=plan.messages, _computer_frame_error=False)
        runner = ToolLoopRunner.__new__(ToolLoopRunner)
        runner._get_computer = lambda: object()
        stamps = runner._computer_frames(turn, capture=True)
        assert stamps == {(obs.observation_id, obs.image_sha256)}
        assert runner._computer_frames(turn) == stamps and not turn._computer_frame_error
        # Real native request conversion, not prose describing a crop.
        wire = client()._convert_messages_with_tools(turn.messages)
        images = [
            block
            for item in wire
            for block in item.get("content", [])
            if block.get("type") == "input_image"
        ]
        assert len(images) == 1
        assert base64.b64decode(images[0]["image_url"].split(",", 1)[1]) == observed["image_bytes"]
        action.update(
            observation_id=obs.observation_id,
            source_revision=obs.source.source_revision,
            operation="click",
            x=0,
            y=0,
        )
        result = await controller.act(ctx, action)
        assert result["status"] == "verified"
        assert calls[0]["action"] == {"type": "click", "x": 110, "y": 204}
        assert all(value == crop for value in crops)
