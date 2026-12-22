"""Odin 4.41.0's tests/test_computer_x11_guardian_r10_extra.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.computer.runtime import x11_guardian as g
from src.computer.runtime import x11_owned_device as devices


def native():
    n = Mock()
    n.independent_pointer = False
    n.identity.return_value = (11, 12)
    n.held.return_value = {"keys": set(), "buttons": set()}
    n.physical_held.return_value = {"keys": set(), "buttons": set()}
    n.physical_events.return_value = []
    n.owned_release_state.return_value = {"keys": set(), "buttons": set()}
    return n


@pytest.mark.parametrize(
    "case,reason",
    [
        ("ok", None),
        ("popup", None),
        ("modified_click", None),
        ("repeated_click", None),
        ("ordinary_drag", None),
        ("ordinary_drag_replaced", None),
        ("painted_stroke", None),
        ("stale", "stale_source"),
        ("topology", "stale_source"),
        ("invalid", "invalid_point"),
        ("outside", "point_outside_source"),
        ("drag_outside", "point_outside_application"),
        ("pointer_move", "shared_pointer_changed"),
        ("pointer_button", "shared_pointer_changed"),
        ("key", None),
    ],
)
def test_execute_revalidates_application_and_always_closes(monkeypatch, case, reason):
    selected = {"index": 0}
    topology = SimpleNamespace(monitors=[SimpleNamespace(x=0, y=0, width=100, height=100)])
    connection, scope, n, helper = Mock(), Mock(unsafe=True), native(), Mock()
    connection.topology.return_value = topology
    connection.named_sources.return_value = [] if case == "stale" else [selected]
    helper.process.poll.return_value = None
    n.pointer.return_value = (99, 99) if case in {"pointer_move", "pointer_button"} else (10, 20)
    config = dict(display_name=":fake", xauthority=None, monitor_names=["fake"], app_profile="xed")
    for name, module in {
        "x11_attached": SimpleNamespace(
            attachment_configuration=lambda *a: config, worker_environment=lambda *a: {}
        ),
        "x11_attached_worker": SimpleNamespace(AttachedConnection=lambda *a: connection),
        "x11_owned_device": SimpleNamespace(
            open_input=lambda *a, **k: n,
            UnsupportedCharacters=devices.UnsupportedCharacters,
            X11DeviceError=devices.X11DeviceError,
        ),
        "x11_app_scope": SimpleNamespace(AppScope=lambda *a: scope),
    }.items():
        monkeypatch.setitem(sys.modules, "src.computer.runtime." + name, module)
    monkeypatch.setattr(g, "InjectionHelper", lambda *a, **k: helper)
    steps = [("key", 38, True)] if case == "key" else [("move", 10, 20), ("button", 1, True)]
    if case in {"popup", "drag_outside"}:
        steps = [("move", 70, 80), ("button", 1, True)]
        n.pointer.return_value = (70, 80)
    if case == "invalid":
        steps = [("move", 1.5, 2)]
    if case == "outside":
        steps = [("move", 101, 2)]
    if case == "pointer_move":
        steps = [("move", 10, 20), ("move", 11, 21)]
    if case in {"ordinary_drag", "ordinary_drag_replaced", "painted_stroke"}:
        steps = [
            ("move", 10, 20),
            ("button", 1, True),
            ("wait", 0.1),
            ("move", 11, 21),
            ("button", 1, False),
        ]
    if case == "ordinary_drag_replaced":
        scope.assert_drag_destination.side_effect = g.GuardianFailure("pointer_scope_changed")
    monkeypatch.setattr(g, "input_steps", lambda *a: steps)

    class Exerciser:
        def __init__(self, native, child, validate, **kwargs):
            self.validate = validate

        def run(self, actual, *, paced=False):
            assert actual == steps
            if case == "topology":
                connection.topology.return_value = None
            for step in actual:
                self.validate(step)
                if step[0] == "move" and case in {"ordinary_drag", "painted_stroke"}:
                    n.pointer.return_value = step[1:]
            return {"status": "executed"}

    monkeypatch.setattr(g, "Guardian", Exerciser)
    request = dict(
        config,
        selected=selected,
        scope={"rect": [0, 0, 50, 50]},
        action={"type": "click"},
        input_mode="shared",
        expected_device_identity=[11, 12],
    )
    if case == "drag_outside":
        request["action"] = {"type": "polyline", "points": [[10, 20], [70, 80]], "duration": 0.1}
    if case in {"ordinary_drag", "ordinary_drag_replaced", "painted_stroke"}:
        request["action"] = {"type": "polyline", "points": [[10, 20], [11, 21]], "duration": 0.1}
        if case != "painted_stroke":
            request["action"]["ordinary_drag"] = True
    if case == "modified_click":
        request["action"]["modifiers"] = ["ctrl"]
    if case == "repeated_click":
        request["action"]["count"] = 2
    authorize = Mock()
    if case in {"stale", "drag_outside"}:
        receipt = g.execute(request, authorize=authorize)
        assert receipt["status"] == "unavailable" and not receipt["injected"]
        assert receipt["released"] and receipt["reason"] == reason
        assert receipt["diagnostics"] == {
            "phase": "preflight",
            "steps_planned": 0 if case == "stale" else 2,
            "steps_completed": 0,
            "release": "confirmed",
            "reason": reason,
        }
        authorize.assert_not_called()
        helper.fence.assert_not_called()
    elif reason:
        with pytest.raises(g.GuardianFailure, match=reason):
            g.execute(request, authorize=authorize)
    elif case == "ordinary_drag_replaced":
        with pytest.raises(g.GuardianFailure, match="pointer_scope_changed"):
            g.execute(request, authorize=authorize)
        authorize.assert_called_once_with(helper)
        scope.assert_drag_destination.assert_called_once_with(request["scope"], (11, 21))
        assert not any(
            call.kwargs.get("point") == (11, 21) for call in scope.assert_snapshot.call_args_list
        )
    else:
        assert g.execute(request, authorize=authorize) == {"status": "executed"}
        authorize.assert_called_once_with(helper)
        assert scope.assert_snapshot.call_count >= 2
        if case == "popup":
            scope.assert_snapshot.assert_called_with(
                request["scope"],
                topology.monitors[0],
                point=(70, 80),
                pointer_query=n.query_pointer,
                allow_decoration=True,
            )
        if case in {"modified_click", "repeated_click"}:
            scope.assert_snapshot.assert_called_with(
                request["scope"],
                topology.monitors[0],
                point=(10, 20),
                pointer_query=n.query_pointer,
            )
        if case in {"ordinary_drag", "painted_stroke"}:
            pointer_checks = [
                call.kwargs
                for call in scope.assert_snapshot.call_args_list
                if "point" in call.kwargs
            ]
            assert [
                (call["point"], call.get("held_drag"), call.get("allow_decoration"))
                for call in pointer_checks
            ] == [
                ((10, 20), None, None),
                ((10, 20), True if case == "ordinary_drag" else None, None),
                ((11, 21), None, None),
            ]
            if case == "ordinary_drag":
                scope.assert_drag_destination.assert_called_once_with(request["scope"], (11, 21))
            else:
                scope.assert_drag_destination.assert_not_called()
    connection.close.assert_called_once()
    if case != "stale":
        n.close.assert_called_once()
        if case != "drag_outside":
            helper.fence.assert_called_once()
