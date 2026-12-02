"""Native R11 contracts in-process, using Python-owned ctypes storage only."""
from unittest.mock import Mock

import pytest

from src.computer.runtime import x11_owned_device as m
from tests.test_desktop_odin_4300_computer_x11_owned_device_r5 import Fake


@pytest.fixture
def abi(monkeypatch):
    fake = Fake()
    monkeypatch.setattr(m, "_load_native", lambda: (fake.x, fake.xi, fake.xt))
    monkeypatch.setattr(m, "_endpoint_keymap", lambda *_: "map-v1")
    monkeypatch.setattr(m.C, "CDLL", Mock(side_effect=AssertionError("real ABI forbidden")))
    return fake


@pytest.fixture
def device(abi):
    native = m.ExistingXTest(":987")
    yield abi, native
    native.close()


class Function:
    """Callable accepting ctypes declarations without crossing a native ABI."""
    def __init__(self, result=0):
        self.result, self.calls = result, []

    def __call__(self, *args):
        self.calls.append(args)
        return self.result(*args) if callable(self.result) else self.result


@pytest.mark.parametrize("fault,reason", [
    ("cookie", "physical_event_data_unavailable"), ("null", "physical_event_data_unavailable"),
    ("code", "physical_event_code_invalid"), ("overflow", "physical_event_queue_overflow"),
])
def test_raw_event_loss_permanently_invalidates_endpoint(device, fault, reason):
    fake, native = device
    fake.add_event(6, 13, 0 if fault == "code" else 38)
    if fault == "cookie":
        fake.x.XGetEventData = lambda *_: 0
    elif fault == "null":
        fake.events[0].cookie.data = None
    elif fault == "overflow":
        fake.events = [m._Event() for _ in range(4096)]
    with pytest.raises(m.X11DeviceError, match=reason):
        native.physical_events()
    assert native._invalidated
    with pytest.raises(m.X11DeviceError, match="device_topology_changed"):
        native.identity()


def test_raw_event_filter_mapping_and_text_state(device):
    fake, native = device
    for source, kind in [(5, 13), (8, 13), (6, 13), (6, 14), (7, 15), (7, 16), (6, 99)]:
        fake.add_event(source, kind)
    assert native.physical_events() == [("keys", 38, True), ("keys", 38, False),
                                         ("buttons", 38, True), ("buttons", 38, False)]
    assert native.physical_seen
    event = m._Event()
    event.type = 34
    fake.events.append(event)
    assert native.physical_events() == []
    fake.map_values[0] = 99
    fake.events.append(event)
    assert native.physical_events() == [("mapping", 0, True)]
    native._text_state = (0, 0, 0)
    assert native.physical_events() == [("mapping", 0, True)]
    fake.x.XkbGetState = lambda *_: 1
    with pytest.raises(m.X11DeviceError, match="keyboard_state_unavailable"):
        native.physical_events()
    fake.x.XkbGetState = lambda d, ident, p: setattr(p._obj, "group", 1) or 0
    with pytest.raises(m.X11DeviceError, match="keyboard_state_changed"):
        native.physical_events()


def persistent_fixture(fake):
    prefix = m.PersistentXTest.prefix
    rows = [(12, prefix + " pointer", 1, 13, True),
            (13, prefix + " keyboard", 2, 12, True),
            (14, prefix + " XTEST pointer", 3, 12, True),
            (15, prefix + " XTEST keyboard", 4, 13, True)]
    fake.states.update({14: {"buttons": set()}, 15: {"keys": set()}})
    fake.x.XGrabServer = lambda *_: fake.calls.append(("grab",))
    fake.x.XUngrabServer = lambda *_: fake.calls.append(("ungrab",))
    fake.xi.XISetClientPointer = (
        lambda d, w, ident: fake.calls.append(("client_pointer", ident)) or 0)
    fake.xi.XISetFocus = (
        lambda d, ident, window, t: fake.calls.append(("focus", ident, window)) or 0)
    def add(d, pointer, count):
        spec = pointer._obj
        assert (spec.type, spec.name, spec.send_core, spec.enable, count) == (
            1, prefix.encode(), 1, 1, 1)
        fake.calls.append(("add",))
        fake.rows.extend(rows)
        return 0
    fake.xi.XIChangeHierarchy = add
    return rows


