"""Post-action images are evidence until the live delivery gate accepts them."""


import pytest

from src.computer.models import ComputerError
from src.computer.policy import FRAME_FRESH_SECONDS
from tests.test_computer_keyboard_grounding_r6 import fixture


def followup(action, view):
    return {
        **action,
        "action_id": "next",
        "observation_id": view["observation_id"],
        "source_id": view["source"]["source_id"],
        "source_revision": view["source"]["source_revision"],
    }


@pytest.mark.parametrize("fault", ["age", "digest", "generation", "geometry"])
async def test_post_action_frame_cannot_authorize_stale_or_mismatched_input(
    tmp_path, monkeypatch, fault
):
    async with fixture(tmp_path, monkeypatch) as (controller, context, action, state, calls):
        action.update(operation="key", key="Right")
        result = await controller.act(context, action)
        view = result["next_observation"]
        obs = controller._live[action["session_id"]].observations[view["observation_id"]]
        if fault == "age":
            monkeypatch.setattr(
                controller, "monotonic", lambda: obs.captured_at + FRAME_FRESH_SECONDS + 1
            )
        elif fault == "generation":
            controller.store.set_state(action["session_id"], "paused", revoke=True)
        if fault in {"age", "digest", "generation"}:
            with pytest.raises(ComputerError):
                await controller.validate_observation_delivery(
                    context, obs.frame_metadata, "wrong" if fault == "digest" else obs.image_sha256
                )
        else:
            await controller.validate_observation_delivery(
                context, obs.frame_metadata, obs.image_sha256
            )
            state["binding"]["window"] = 999
            refused = await controller.act(context, followup(action, view))
            assert refused["execution"]["injected"] is False
            assert refused["reason"] == "x11_recovery_view_required"
        assert len(calls) == 1


