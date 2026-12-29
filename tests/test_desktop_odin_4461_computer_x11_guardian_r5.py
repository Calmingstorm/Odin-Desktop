"""Odin 4.46.1 attached keyboard capability case. No display or real children."""

import base64
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from src.computer.geometry import AffineTransform
from src.computer.runtime import x11_attached as attached
from tests.test_computer_x11_guardian_r5 import backend
from tests.test_computer_x11_guardian_r5 import prohibit_real_children as prohibit_real_children


async def observed(monkeypatch, *, device_extra=None):
    b = backend(input_enabled=True)
    state = {
        "binding": {
            "focused": True,
            "modal": None,
            "modal_kind": None,
            "process": {"pid": 17, "start_ticks": 300},
            "window": 90,
            "topology": "fixture",
            "source_rect": [100, 200, 40, 20],
            "transient_chain": [],
            "rect": [100, 200, 40, 20],
            "source_origin": [100, 200],
        },
        "image": b"before",
    }
    monitor = {"name": "fixture", "width": 40, "height": 20, "index": 0}

    async def read(operation, **kwargs):
        if operation == "sources":
            return {"sources": [monitor]}
        if operation == "scope_readiness":
            return {"scope_readiness": [{"name": "fixture", "eligible": True, "reason": None}]}
        if operation == "input_capabilities":
            return {
                "released": True,
                "pointer": "shared",
                "keyboard_focus": "shared",
                "persistent_input_devices": False,
                "owned_devices": "not_created",
                "device_identity": [11, 12],
                **(device_extra or {}),
            }
        return {
            "ok": True,
            "source_width": 40,
            "source_height": 20,
            "width": 20,
            "height": 10,
            "resize_scale": [1, 2],
            "delivered_to_source": AffineTransform(a=2, e=2).public(),
            "input_scope": copy.deepcopy(state["binding"]),
            "image": base64.b64encode(state["image"]).decode(),
        }

    monkeypatch.setattr(b, "_read_worker", read)
    monkeypatch.setattr(b, "_start_device_lifecycle", lambda: read("input_capabilities"))
    monkeypatch.setattr(b, "_start_topology", AsyncMock())
    await b.start("guardian-stub")
    return b, state, await b.observe()


async def test_session_reports_missing_keyboard_library_without_disabling_clicks(monkeypatch):
    from src.computer.runtime import x11_attached_worker as worker
    from src.computer.runtime import x11_owned_device as device

    probe = SimpleNamespace(_topology=lambda: [], owned_release_state=lambda: {},
                            identity=lambda: [11, 12], close=lambda: None)
    monkeypatch.setattr(device, "ExistingXTest", lambda name: probe)

    def cdll(name):
        assert name == "libxkbcommon-x11.so.0"
        raise OSError()

    monkeypatch.setattr(device.C, "CDLL", cdll)
    request = dict(operation="input_capabilities", display_name=":177",
                   xauthority="", monitor_names=["fixture"])
    caps = worker.run(request)
    b, _, frame = await observed(monkeypatch, device_extra=caps)
    assert b.input_supported and frame.focused
    assert b.input_limits["text"] == "unavailable"
    assert b.input_limits["keyboard_blocker"] == "libxkbcommon_x11_missing"
    assert "keyboard_blocker" not in attached.X11AttachedBackend.input_limits
    monkeypatch.setattr(device.C, "CDLL", lambda name: object())
    assert "keyboard_blocker" not in worker.run(request)
    monkeypatch.setattr(device.C, "CDLL", Mock(side_effect=OSError("bad ELF")))
    assert "keyboard_blocker" not in worker.run(request)
