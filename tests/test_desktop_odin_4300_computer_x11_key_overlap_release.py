"""Odin 4.27.0's key-overlap integration case (PR #753) in Desktop form.

Odin's tests/test_computer_x11_key_overlap_release.py runs here unchanged except this one
case, which builds the base ComputerIntegration: in Desktop that integration refuses every
call on its own (Desktop's binding, src/desktop/computer_binding.py, supplies the owner
authority). This form grants the owner check exactly as the case already stands in for
`_context`; every other line and assertion is Odin's. It proves that a key-only physical
overlap returns a recoverable interruption without ending the live session, reusing its
delivered frame, or dispatching the same action again (Odin's PR #164 review).
"""

from copy import deepcopy
from types import SimpleNamespace

from src.computer.integration import ComputerIntegration
from tests.test_computer_keyboard_grounding_r6 import fixture
from tests.test_computer_x11_key_overlap_release import overlap_receipt


async def test_controller_keeps_session_and_integration_never_replays(tmp_path, monkeypatch):
    from tests.test_computer_native_vision_r5 import client, serving

    async with fixture(tmp_path, monkeypatch) as (controller, context, action, state, calls):
        action.update(operation="polyline", points=[[2, 2], [10, 7]], duration=0.2)
        backend = controller._live[action["session_id"]].backend
        raw, *_ = overlap_receipt()

        async def partial(payload):
            calls.append(deepcopy(payload))
            return deepcopy(raw)

        monkeypatch.setattr(backend, "_input_worker", partial)
        bot = SimpleNamespace(
            config=SimpleNamespace(computer=SimpleNamespace(enabled=True)),
            host_access_manager=SimpleNamespace(is_host_allowed=lambda *_: True),
            tool_executor=SimpleNamespace(check_permission=lambda *_: None),
        )
        service = ComputerIntegration(bot, controller=controller)
        monkeypatch.setattr(service, "_context", lambda _: context)
        # Desktop form: the owner authority Desktop's binding would supply.
        monkeypatch.setattr(service, "_authorize", lambda candidate: candidate == context)
        turn = SimpleNamespace(user_id=context.owner_id,
                               message=SimpleNamespace(channel=SimpleNamespace(id=context.channel_id)),
                               _computer_serving=serving(client()))
        block = SimpleNamespace(id="overlap", name="computer_act", input=action)
        with service.foreground(turn, block):
            result = await service._tool(block.name, action)
        # It can be an inline fresh-view envelope; inspect the actual receipt.
        receipt = result.get("__computer_action_receipt__", result)
        assert receipt["status"] == "not_satisfied"
        assert receipt["native_status"] == "interrupted"
        assert receipt["execution"]["released"] is True
        assert receipt["terminal"] is False and receipt["recoverable"] is True
        assert receipt["replay_permitted"] is False
        assert action["session_id"] in controller._live
        assert not backend._release_failed and not backend._paused
        assert action["session_id"] not in controller._delivered_observations
        replay = await controller.act(context, action)
        assert replay["status"] == "interrupted"
        assert len(calls) == 1
