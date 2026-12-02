"""Odin 4.27.0's X11 turn-end pause and next-request resume, through Desktop's real binding.

Request one starts an attached X11 task and ends cleanly: the task pauses. The next
request in the same conversation asks for a view: the binding resumes the task and
returns fresh pixels without sending any earlier plan. Real request admission, the
real controller and store; the X11 adapter is Odin's fake (no display).
"""

from types import SimpleNamespace

import pytest

from src.computer.controller import ComputerController
from src.computer.store import ComputerStore
from tests.test_computer_native_vision_r5 import client, serving
from tests.test_computer_x11_turn_continuity import TurnBackend
from tests.test_desktop_computer_binding import execute
from tests.test_desktop_computer_binding import graph as binding_graph

graph = binding_graph  # the real request admission and binding, every native edge stubbed


def block(name, values):
    return SimpleNamespace(name=name, id=f"{name}-call", input=values)


@pytest.fixture
def x11(graph, tmp_path):
    backend = TurnBackend()
    store = ComputerStore(tmp_path / "computer.sqlite3", tmp_path / "evidence")
    controller = ComputerController(store, lambda _app: backend, graph.computer._authorize,
                                    enabled=True)
    graph.computer.controller = controller
    yield SimpleNamespace(backend=backend, store=store, controller=controller)


async def start_then_end(g, x, *, completed):
    seen = {}

    async def first(_message, st):
        st._computer_serving = serving(client())
        with g.computer.foreground(st, block("computer_session", {"operation": "start"})):
            context = g.computer._context(st)
            session = await x.controller.session(context, {"operation": "start"})
            live = x.controller._live[session["session_id"]]
            observation = live.observations[session["observation_id"]]
            await x.controller.validate_observation_delivery(
                context, observation.frame_metadata, observation.image_sha256)
        seen["session"] = session
        # What the tool loop reports when the turn ends.
        await g.computer.finish_turn(st, completed=completed)

    await execute(g, first, sid="first")
    return seen["session"]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_image", [False, True])
@pytest.mark.parametrize("name,values", [
    ("computer_observe", {}),
    ("computer_session", {"operation": "start"}),
    ("computer_act", {"operation": "click", "action_id": "old-plan", "x": 1, "y": 1}),
])
async def test_a_clean_turn_end_pauses_and_the_next_visual_request_resumes(
        graph, x11, monkeypatch, name, values, bad_image):
    """Odin's visual-resume matrix through Desktop's binding: a bare start resumes the
    existing task too, and an image that cannot be encoded after the resume still proves
    the resume without dispatching or replaying anything."""
    import json

    g, x = graph, x11
    try:
        session = await start_then_end(g, x, completed=True)
        sid = session["session_id"]
        assert x.store.get_session(sid).state == "paused"
        assert x.backend.pauses == 1 and x.backend.resumes == 0
        if bad_image:
            def broken(_):
                raise ValueError("invalid image")
            monkeypatch.setattr(g.computer, "output_image", broken)
        results = {}

        async def second(_message, st):
            st._computer_serving = serving(client())
            call = block(name, values)
            with g.computer.foreground(st, call):
                result = await g.computer._tool(name, values)
                results["result"] = result
                if bad_image:
                    return
                assert sid not in x.controller._delivered_observations
                await g.computer.validate_delivery(st, call, result)
                assert sid in x.controller._delivered_observations

        await execute(g, second, sid="second")
        result = results["result"]
        # Fresh pixels only: the earlier plan (the old click) is never sent.
        assert x.backend.resumes == 1 and not x.backend.actions
        if bad_image:
            assert result.ok
            public = json.loads(result.output)
            assert public["turn_resumed"] is True
            assert public["requested_action_dispatched"] is False
            assert public["replay_permitted"] is False
            assert public["next_action"] == "observe_fresh"
            assert sid not in x.controller._delivered_observations
        else:
            assert "__image_block__" in result
            assert '"turn_resumed":true' in result["__prompt__"]
            assert x.backend.captures == 2
        # The second request ended without a report, so its backstop stopped the task.
        assert x.store.get_session(sid).state != "active"
    finally:
        await x.controller.close()
        x.store.close()


@pytest.mark.asyncio
async def test_a_cancelled_turn_stops_and_nothing_resumes(graph, x11):
    g, x = graph, x11
    try:
        session = await start_then_end(g, x, completed=False)
        sid = session["session_id"]
        assert x.store.get_session(sid).state == "cancelled"
        assert x.backend.pauses == 0

        async def second(_message, st):
            st._computer_serving = serving(client())
            with g.computer.foreground(st, block("computer_observe", {})):
                assert await x.controller.resume_turn(g.computer._context(st)) is None

        await execute(g, second, sid="second")
        assert x.backend.resumes == 0 and x.backend.captures == 1
    finally:
        await x.controller.close()
        x.store.close()


@pytest.mark.asyncio
async def test_status_in_the_next_request_neither_resumes_nor_captures(graph, x11):
    g, x = graph, x11
    try:
        session = await start_then_end(g, x, completed=True)
        statuses = {}

        async def second(_message, st):
            st._computer_serving = serving(client())
            values = {"operation": "status"}
            with g.computer.foreground(st, block("computer_session", values)):
                statuses["status"] = await g.computer._tool("computer_session", values)

        await execute(g, second, sid="second")
        assert '"state":"paused"' in statuses["status"].output
        assert x.backend.resumes == 0 and x.backend.captures == 1
        assert x.store.get_session(session["session_id"]).state in {"paused", "cancelled"}
    finally:
        await x.controller.close()
        x.store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_image", [False, True])
async def test_start_delivers_one_initial_view_never_input_authority(graph, x11, monkeypatch,
                                                                     bad_image):
    """Odin's test_computer_x11_initial_view, through Desktop's binding instead of his."""
    from src.computer.models import ComputerError
    from src.computer.vision import VisionError

    g, x = graph, x11
    if bad_image:
        def broken(_):
            raise ValueError("invalid image")
        monkeypatch.setattr(g.computer, "output_image", broken)
    try:
        async def first(_message, st):
            st._computer_serving = serving(client())
            values = {"operation": "start"}
            call = block("computer_session", values)
            with g.computer.foreground(st, call):
                result = await g.computer._tool("computer_session", values)
                grant = x.store.find_session(g.computer._context(st))
                assert grant.state == "active" and x.backend.captures == 1
                assert grant.session_id not in x.controller._delivered_observations
                if bad_image:
                    assert result.ok and '"next_action": "observe_fresh"' in result.output
                    assert '"state": "active"' in result.output
                    return
                assert "__image_block__" in result
                assert '"state":"active"' in result["__prompt__"]
                await g.computer.validate_delivery(st, call, result)
                assert grant.session_id in x.controller._delivered_observations
                with pytest.raises((ValueError, ComputerError, VisionError)):
                    await g.computer.validate_delivery(st, call, result)

        await execute(g, first, sid="first")
        assert x.backend.actions == []
    finally:
        await x.controller.close()
        x.store.close()
