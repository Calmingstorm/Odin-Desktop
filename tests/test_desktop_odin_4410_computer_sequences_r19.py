"""Odin 4.41.0's tests/test_computer_sequences_r19.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

from contextlib import asynccontextmanager
from dataclasses import replace
from io import BytesIO
from unittest.mock import AsyncMock

import pytest
from PIL import Image, ImageDraw

from src.computer.controller import ComputerController
from src.computer.models import BackendCapabilities, RequestContext
from src.computer.store import ComputerStore
from tests.test_computer_actions_r4 import Backend
from tests.test_computer_gui_actions_r5 import changed


def raster(rect=None):
    image = Image.new("RGB", (240, 160), "white")
    if rect:
        ImageDraw.Draw(image).rectangle(rect, fill="black")
    stream = BytesIO()
    image.save(stream, "PNG")
    return stream.getvalue()


@asynccontextmanager
async def rig(tmp_path, monkeypatch, *, platform="x11", environment="existing_session"):
    monkeypatch.setattr(
        "tests.test_computer_contract_r1.Stub.capabilities",
        BackendCapabilities(platform, environment, "shared", "shared", "verified", "verified"),
    )
    backend = Backend()
    backend.input_supported = True
    backend.pause = AsyncMock(return_value={"released": True})
    store = ComputerStore(tmp_path / "db", tmp_path / "evidence")
    controller = ComputerController(store, lambda _: backend, lambda _: True, enabled=True)
    context = RequestContext("owner", "channel", "turn", "host")
    try:
        start = {"operation": "start"}
        if environment == "isolated":
            start["app"] = "fixture"
        grant = await controller.session(context, start)
        action = {
            "session_id": grant["session_id"],
            "generation": 1,
            "consent_generation": 1,
            "source_id": "opaque",
            "source_revision": 1,
        }
        observe = backend.observe
        state = {"image": raster(), "modal": None, "modal_kind": None}
        backend.source = replace(
            backend.source, pixel_width=240, pixel_height=160, input_width=240, input_height=160
        )

        async def capture(**kwargs):
            return replace(
                await observe(),
                width=240,
                height=160,
                image_bytes=state["image"],
                modal=state["modal"],
                modal_kind=state["modal_kind"],
            )

        backend.observe = capture
        observed = await controller.observe(
            context, {"session_id": action["session_id"], "generation": 1}
        )
        obs = controller._live[action["session_id"]].observations[observed["observation_id"]]
        await controller.validate_observation_delivery(
            context, obs.frame_metadata, obs.image_sha256
        )
        binding = {
            key: action[key]
            for key in (
                "session_id",
                "generation",
                "consent_generation",
                "source_id",
                "source_revision",
            )
        }
        binding["observation_id"] = obs.observation_id
        yield controller, backend, context, binding, state
    finally:
        await controller.close()
        store.close()


def click(action_id, x=30, y=30, expectation="visual_change"):
    return {
        "action_id": action_id,
        "operation": "click",
        "x": x,
        "y": y,
        "expect": {"type": expectation},
    }


def plan(binding, *steps):
    return {**binding, "action_id": "plan", "operation": "sequence", "steps": list(steps)}


def stroke_dispatch(payload, state, *, raster_change=True):
    if raster_change:
        with Image.open(BytesIO(state["image"])) as image:
            ImageDraw.Draw(image).line([tuple(p) for p in payload["points"]], fill="black", width=3)
            stream = BytesIO()
            image.save(stream, "PNG")
            state["image"] = stream.getvalue()
    raw = changed(payload, change=raster_change)
    raw.update(
        status="executed",
        reason="complete",
        diagnostics={
            "phase": "complete",
            "release": "confirmed",
            "reason": "complete",
            "steps_planned": 5,
            "steps_completed": 5,
        },
    )
    return raw


@pytest.mark.parametrize("operation,measured", [("click", False), ("drag", False), ("drag", True)])
async def test_only_measured_drag_can_continue(tmp_path, monkeypatch, operation, measured):
    async with rig(tmp_path, monkeypatch) as (c, b, ctx, binding, state):

        async def execute(payload):
            if payload["type"] == "polyline":  # drag lowers to a native held-button stroke
                raw = stroke_dispatch(payload, state)
                if not measured:
                    # Even a full line of changed pixels cannot replace a bound comparison.
                    raw.pop("postcondition")
                return raw
            if measured:
                return changed(payload)
            return {"status": "executed", "injected": True, "released": True}

        b.hook = execute
        first = (
            click("first")
            if operation == "click"
            else {
                "action_id": "first",
                "operation": "drag",
                "points": [[20, 20], [160, 20]],
                "duration": 0.1,
                "expect": {"type": "visual_change"},
            }
        )
        request = plan(binding, first, click("later", 210, 145))
        result = await c.act(ctx, request)
        step = result["verification"]["steps"][0]
        if measured:
            assert result["status"] == step["status"] == "verified"
            assert step["verification"]["semantic_mark_verified"] is False
            assert [p["type"] for p in b.calls] == ["polyline", "click"]
        else:
            assert step["status"] == "executed"
            assert result["reason"] == "sequence_step_not_verified"
            assert len(b.calls) == 1
        await c.act(ctx, request)
        assert len(b.calls) == (2 if measured else 1)
