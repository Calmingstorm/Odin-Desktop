"""Odin 4.27.0's X11 turn-continuity cases (PR #749) that Desktop runs in Desktop form.

Odin's tests/test_computer_x11_turn_continuity.py runs here unchanged except these:

- `test_visual_tool_resumes_with_pixels_without_forwarding_old_plan` (all six variants:
  observe, a bare `start` resuming the existing task, and act, each with and without an
  image-encoding failure) builds the base ComputerIntegration, which in Desktop refuses every
  call on its own (Desktop's binding supplies the owner authority). This form grants the
  owner check exactly as the case already stands in for `_context`; every other line and
  assertion is Odin's (Odin's PR #164 review).
- The `{"surface": "webui"}` variant of the auto-resume identity test: Desktop's
  `foreground()` admits only its own surface, so that context is refused outright instead
  of returning no resume; nothing resumes and the task stays paused either way.
"""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from src.computer.integration import ComputerIntegration
from src.computer.models import ComputerError
from tests.test_computer_native_vision_r5 import client, serving
from tests.test_computer_x11_turn_continuity import setup


@pytest.mark.parametrize("bad_image", [False, True])
@pytest.mark.parametrize("name,values", [
    ("computer_observe", {}),
    ("computer_session", {"operation": "start"}),
    ("computer_act", {"operation": "click", "action_id": "old-plan", "x": 1, "y": 1}),
])
async def test_visual_tool_resumes_with_pixels_without_forwarding_old_plan(
        tmp_path, monkeypatch, name, values, bad_image):
    async with setup(tmp_path) as (controller, backend, ctx, session):
        await controller.finish_turn(ctx)
        later = replace(ctx, turn_id="later")
        bot = SimpleNamespace(
            config=SimpleNamespace(computer=SimpleNamespace(enabled=True)),
            host_access_manager=SimpleNamespace(is_host_allowed=lambda *_: True),
            tool_executor=SimpleNamespace(check_permission=lambda *_: None),
        )
        integration = ComputerIntegration(bot, controller=controller)
        if bad_image:
            def broken(_):
                raise ValueError("invalid image")
            monkeypatch.setattr(integration, "output_image", broken)
        monkeypatch.setattr(integration, "_context", lambda _: later)
        # Desktop form: the owner authority Desktop's binding would supply.
        monkeypatch.setattr(integration, "_authorize", lambda candidate: candidate == later)
        turn = SimpleNamespace(user_id="owner", _computer_serving=serving(client()),
                               message=SimpleNamespace(channel=SimpleNamespace(id="channel")))
        if name == "computer_session":
            from src.llm.strict_tool_adapter import compile_catalog
            from src.tools.defs.computer import computer_definitions
            from tests.test_computer_slice4_contract import complete, settings, wire_schema

            adapter = compile_catalog(computer_definitions(settings()))
            wire = complete({"payload": values}, wire_schema(adapter, name))
            values = adapter.accept(name, wire)
            assert values == {"operation": "start"}
        block = SimpleNamespace(id="resume", name=name, input=values)
        with integration.foreground(turn, block):
            result = await integration._tool(name, values)
            if bad_image:
                import json

                assert result.ok
                public = json.loads(result.output)
                assert public["turn_resumed"] is True
                assert public["requested_action_dispatched"] is False
                assert public["replay_permitted"] is False
                assert public["next_action"] == "observe_fresh"
                assert not backend.actions and backend.resumes == 1
                assert session["session_id"] not in controller._delivered_observations
                return
            assert "__image_block__" in result
            assert '"turn_resumed":true' in result["__prompt__"]
            assert not backend.actions and backend.resumes == 1
            assert backend.captures == 2
            assert session["session_id"] not in controller._delivered_observations
            await integration.validate_delivery(turn, block, result)
            assert session["session_id"] in controller._delivered_observations


async def test_auto_resume_refuses_a_webui_surface_outright(tmp_path):
    async with setup(tmp_path) as (controller, backend, ctx, session):
        await controller.finish_turn(ctx)
        other = replace(ctx, surface="webui")
        with pytest.raises(ComputerError, match="foreground_only"):
            await controller.resume_turn(other, session_id=session["session_id"])
        assert not backend.resumes
        assert controller.store.get_session(session["session_id"]).state == "paused"
