"""Odin 4.41.0's tests/test_computer_r19_delivery.py:
the case his 4.37.0 to 4.41.0 changed.
"""

from copy import deepcopy

from tests.test_desktop_odin_4410_computer_keyboard_grounding_r6 import fixture


async def test_partial_native_action_keeps_progress_and_never_replays(tmp_path, monkeypatch):
    async with fixture(tmp_path, monkeypatch) as (controller, context, action, state, calls):
        action.update(operation="polyline", points=[[2, 2], [10, 7]], duration=0.2)
        backend = controller._live[action["session_id"]].backend

        async def partial(payload):
            calls.append(deepcopy(payload))
            return {
                "status": "unknown",
                "injected": True,
                "released": True,
                "reason": "input_dispatch_expired",
                "diagnostics": {"phase": "dispatch", "steps_planned": 5, "steps_completed": 1},
            }

        monkeypatch.setattr(backend, "_input_worker", partial)
        result = await controller.act(context, action)
        assert result["status"] == "interrupted"
        assert result["execution"]["released"] is True
        assert result["diagnostics"]["steps_completed"] == 1
        assert result["diagnostics"]["replay_allowed"] is False
        assert action["session_id"] not in controller._delivered_observations
        replay = await controller.act(context, action)
        assert "next_observation" not in replay
        assert replay == {k: v for k, v in result.items() if k != "next_observation"}
        assert len(calls) == 1
