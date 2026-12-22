"""Odin 4.41.0's tests/test_computer_round14_verification.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""
# ruff: noqa: F811 - imported pytest fixtures.

import copy
from unittest.mock import Mock

import pytest

from src.computer.runtime import x11_app_scope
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
