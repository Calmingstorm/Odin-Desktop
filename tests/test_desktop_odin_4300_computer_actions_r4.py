"""Deterministic controller proof only: no display, process, or desktop runtime."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest

from src.computer.controller import ComputerController
from src.computer.geometry import AffineTransform
from src.computer.models import BackendCapabilities, ComputerError, RequestContext
from src.computer.store import ComputerStore
from tests.test_computer_contract_r1 import Stub


def persisted_receipt(result):
    """R16: pixels are first-delivery transport, never replay authority."""
    return {key: value for key, value in result.items() if key != "next_observation"}


def assert_stroke_requires_inspection(result, *, path_changed=False):
    """R19: acknowledged dispatch and raster changes never prove a painted mark."""
    assert result["status"] == "executed"
    assert result["execution"] == {"sent": True, "injected": True, "released": True}
    verification = result["verification"]
    assert verification["status"] == "unavailable"
    assert verification["method"] == "delivered_path_pixels_after_release"
    assert verification["scope"] == "requested_path_raster_evidence_only"
    assert verification["semantic_mark_verified"] is False
    assert verification["reason"] == (
        "requested_mark_requires_visual_inspection"
        if path_changed
        else "no_requested_path_raster_change"
    )


class Backend(Stub):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.hook = None
        self.capture_hook = None
        self.modal = None
        self.focused = True
        self.capture_count = 0

    async def observe(self):
        self.capture_count += 1
        if self.capture_hook:
            self.capture_hook(self)
        return replace(await super().observe(), modal=self.modal, focused=self.focused)

    async def act(self, payload):
        self.calls.append(payload)
        if self.hook:
            return await self.hook(payload)
        return self.result(payload)

    def result(self, payload):
        point = self.source.input_point(AffineTransform(), payload["x"], payload["y"], 2, 2)
        return {
            "status": "executed",
            "injected": True,
            "released": True,
            "postcondition": {
                "status": "satisfied",
                "type": "pointer_at",
                "method": "pointer_query_after_release",
                "target_window_matches": True,
                "actual": {"x": int(point[0]), "y": int(point[1])},
                **{
                    key: payload[key]
                    for key in ("source_id", "source_revision", "consent_generation")
                },
            },
        }


@asynccontextmanager
async def setup(tmp_path, *, deliver=True, authorize=None, monotonic=None):
    backend = Backend()
    store = ComputerStore(tmp_path / "db", tmp_path / "evidence")
    controller = ComputerController(
        store,
        lambda _: backend,
        authorize or (lambda _: True),
        enabled=True,
        **({"monotonic": monotonic} if monotonic else {}),
    )
    ctx = RequestContext("owner", "channel", "turn", "host")
    try:
        grant = await controller.session(ctx, {"operation": "start", "app": "fixture"})
        observed = await controller.observe(
            ctx, {"session_id": grant["session_id"], "generation": 1}
        )
        obs = controller._live[grant["session_id"]].observations[observed["observation_id"]]
        if deliver:
            await controller.validate_observation_delivery(
                ctx, obs.frame_metadata, obs.image_sha256
            )
        inp = {
            "session_id": grant["session_id"],
            "generation": 1,
            "consent_generation": 1,
            "source_id": "opaque",
            "source_revision": 1,
            "action_id": "action-1",
            "observation_id": obs.observation_id,
            "operation": "click",
            "x": 1,
            "y": 0,
            "expect": {"type": "pointer_at", "x": 1, "y": 0},
        }
        yield controller, backend, ctx, inp
    finally:
        await controller.close()
        store.close()


@pytest.mark.parametrize(
    "gate", ["existing", "count", "task_deadline", "wall_deadline", "disabled"]
)
async def test_environment_counts_and_deadlines(tmp_path, gate):
    async with setup(tmp_path) as (controller, backend, ctx, inp):
        live = controller._live[inp["session_id"]]
        if gate == "existing":
            live.capabilities = BackendCapabilities(
                "x11", "existing_session", "shared", "shared", "verified", "verified"
            )
        elif gate == "count":
            controller.store.db.execute("UPDATE sessions SET actions=2000")
        elif gate == "task_deadline":
            live.deadline = 0
        elif gate == "wall_deadline":
            controller.store.db.execute("UPDATE sessions SET expires_at=0")
        else:
            controller.enabled = False
        with pytest.raises(ComputerError):
            await controller.act(ctx, inp)
        assert not backend.calls


async def test_concurrent_stop_preserves_acknowledged_input_and_never_replays(tmp_path):
    async with setup(tmp_path) as (controller, backend, ctx, inp):
        entered, release = asyncio.Event(), asyncio.Event()

        async def waiting(payload):
            entered.set()
            await release.wait()
            return backend.result(payload)

        backend.hook = waiting
        task = asyncio.create_task(controller.act(ctx, inp))
        await entered.wait()
        await controller.session(ctx, {"operation": "stop", "session_id": inp["session_id"]})
        release.set()
        result = await task
        assert result["status"] == "verified"
        assert result["execution"] == {"sent": True, "injected": True, "released": True}
        assert result["verification"]["delivery"] == "unavailable"
        assert result["verification"]["next_action"] == "observe_and_reconcile"
        assert "next_observation" not in result and backend.stopped
        assert controller.store.get_session(inp["session_id"]).actions == 1
        assert (await controller.act(ctx, inp)) == result
        assert len(backend.calls) == 1


