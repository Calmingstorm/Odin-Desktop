"""Odin 4.41.0's tests/test_computer_region_truthfulness_r21.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

from tests.test_computer_keyboard_grounding_r6 import fixture

EXPECTED = {"type": "region_changed", "x": 0, "y": 0, "width": 20, "height": 10}


async def test_native_app_mismatch_is_not_verified_by_controller_recapture(tmp_path, monkeypatch):
    async with fixture(tmp_path, monkeypatch) as (controller, context, action, _state, calls):
        backend = controller._live[action["session_id"]].backend
        verify = backend._verify_post_release

        async def lose_native_application(payload, result, *args):
            await verify(payload, result, *args)
            result["postcondition"]["target_application_matches"] = False

        monkeypatch.setattr(backend, "_verify_post_release", lose_native_application)
        action.update(operation="click", x=2, y=2, expect=EXPECTED)
        result = await controller.act(context, action)
        assert result["status"] != "verified"
        assert result["verification"]["target_application_matches"] is False
        assert result["execution"]["released"] is True
        replay = await controller.act(context, action)
        assert replay["status"] != "verified"
        assert len(calls) == 1
