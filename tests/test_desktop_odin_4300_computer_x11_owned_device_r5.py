"""No display connections: native pointers backed exclusively by Python fixtures."""

import ctypes as C  # noqa: N812
from types import SimpleNamespace

import pytest

from src.computer.runtime import x11_owned_device as m

TOPOLOGY = [
    (2, "Virtual core pointer", 1, 3, True),
    (3, "Virtual core keyboard", 2, 2, True),
    (4, "Virtual core XTEST pointer", 3, 2, True),
    (5, "Virtual core XTEST keyboard", 4, 3, True),
    (6, "Human keyboard", 4, 3, True),
    (7, "Human pointer", 3, 2, True),
    (8, "Other seat keyboard", 4, 99, True),
]


def put(pointer, value):
    pointer._obj.value = value


@pytest.fixture(autouse=True)
def fake_endpoint_keymaps(monkeypatch):
    # Fake display pointer 123 must never reach the native xkbcommon/XCB helper.
    # Mismatch and query-failure behavior have dedicated R11 native tests.
    monkeypatch.setattr(m, "_endpoint_keymap", lambda *_: "same_map")


class Fake:
    def __init__(self):
        self.calls, self.events, self.references = [], [], []
        self.states = {4: {"buttons": {1}}, 5: {"keys": {38, 50, 200}},
                       6: {"keys": {38, 65}}, 7: {"buttons": {3}}}
        self.rows = list(TOPOLOGY)
        self.map_values = [0] * 248
        self.x = SimpleNamespace(
            XOpenDisplay=self.open, XCloseDisplay=lambda d: self.calls.append(("close",)),
            XSync=lambda *a: 0, XSetErrorHandler=lambda *a: None,
            XDefaultRootWindow=lambda d: 1, XDefaultScreen=lambda d: 0,
            XDisplayWidth=lambda *a: 800, XDisplayHeight=lambda *a: 600,
            XQueryExtension=self.extension, XPending=lambda d: len(self.events),
            XNextEvent=self.next_event, XGetEventData=lambda *a: 1,
            XFreeEventData=lambda *a: self.calls.append(("free_cookie",)),
            XStringToKeysym=lambda n: 0xFFE1 if n == b"Shift_L" else 0xFF0D,
            XKeysymToKeycode=lambda d, s: 50 if s == 0xFFE1 else 36,
            XkbGetState=self.kb_state, XGetModifierMapping=self.modifiers,
            XFreeModifiermap=lambda *a: None, XDisplayKeycodes=self.range,
            XkbLookupKeySym=self.lookup, XQueryPointer=self.pointer,
            XGetKeyboardMapping=self.keymap, XFree=lambda *a: 0,
        )
        self.xi = SimpleNamespace(
            XIQueryVersion=lambda *a: 0, XIQueryDevice=self.query,
            XIFreeDeviceInfo=lambda *a: None, XOpenDevice=self.open_device,
            XCloseDevice=lambda d, p: self.calls.append(("close_device", p.contents.device_id)),
            XQueryDeviceState=self.state, XFreeDeviceState=lambda *a: None,
            XISelectEvents=lambda *a: 0,
        )
        self.xt = SimpleNamespace(
            XTestQueryExtension=lambda *a: 1,
            XTestFakeDeviceKeyEvent=lambda d, p, code, down, *a: self.inject("key", p, code, down),
            XTestFakeDeviceButtonEvent=lambda d, p, code, down, *a:
                self.inject("button", p, code, down),
            XTestFakeMotionEvent=lambda d, s, x, y, delay: self.calls.append(("move", x, y)) or 1,
        )
        self.mods = 0

    def keymap(self, display, low, count, width):
        put(width, 1)
        return (C.c_ulong * count)(*self.map_values)

    def open(self, name):
        assert name == b":987"
        return 123

    def extension(self, d, name, opcode, event, error):
        put(opcode, 131)
        return 1

    def query(self, d, selector, count):
        assert selector == 0
        put(count, len(self.rows))
        info = (m._Info * len(self.rows))(*[
            m._Info(r[0], r[1].encode(), r[2], r[3], r[4], 0, None) for r in self.rows])
        self.references.append(info)
        return info

    def open_device(self, d, ident):
        self.calls.append(("open_device", ident))
        return C.pointer(m._Device(ident, 0, None))

    def state(self, d, device):
        ident = device.contents.device_id
        states = self.states[ident]
        storage = (m._Bits * len(states))()
        for b, (kind, values) in zip(storage, states.items()):
            b.kind, b.length, b.count = (0 if kind == "keys" else 1), C.sizeof(m._Bits), 256
            for n in values:
                b.bits[n // 8] |= 1 << (n % 8)
        self.references.append(storage)
        return C.pointer(m._State(ident, len(states), C.addressof(storage)))

    def inject(self, kind, p, code, down):
        self.calls.append((kind, p.contents.device_id, code, down))
        return 1

    def add_event(self, source, kind, code=38):
        # Like XI2 on master devices: a slave's edge carries its current master;
        # a device not on any seat cannot send one.
        row = next((r for r in self.rows if r[0] == source), None)
        master = 0 if row is None else row[3] if row[2] in (3, 4) else row[0]
        raw = m._RawPrefix(35, 0, 0, 123, 131, kind, 0, master, source, code, 0)
        self.references.append(raw)
        event = m._Event()
        event.cookie = m._Cookie(35, 0, 0, 123, 131, kind, 1, C.addressof(raw))
        self.events.append(event)

    def next_event(self, d, p):
        event = self.events.pop(0)
        C.memmove(p, C.byref(event), C.sizeof(event))
        return 0

    def kb_state(self, d, spec, p):
        p._obj.base_mods = self.mods
        return 0

    def modifiers(self, d):
        array = (C.c_ubyte * 8)(50, 66, 37, 64, 77, 0, 0, 0)
        self.references.append(array)
        return C.pointer(m._ModifierMap(1, array))

    def range(self, d, low, high):
        put(low, 8)
        put(high, 255)
        return 1

    def lookup(self, d, code, mask, consumed, symbol):
        values = {38: (ord("a"), ord("A")), 10: (ord("1"), ord("!")), 65: (32, 32)}
        put(symbol, values.get(code, (0, 0))[bool(mask & 1)])
        return bool(symbol._obj.value)

    def pointer(self, d, root, r, child, rx, ry, wx, wy, mask):
        put(rx, 70)
        put(ry, 80)
        return 1


@pytest.fixture
def native(monkeypatch):
    fake = Fake()
    monkeypatch.setattr(m, "_load_native", lambda: (fake.x, fake.xi, fake.xt))
    dev = m.ExistingXTest(":987")
    yield fake, dev
    dev.close()


def test_identity_is_the_endpoints_and_detects_their_replacement(native):
    """Other slaves are watched for human input, not part of the identity (4.27.4)."""
    fake, dev = native
    assert dev.identity() == tuple(TOPOLOGY[:4])
    fake.rows[4] = (9, "Human keyboard", 4, 3, True)  # a replugged physical keyboard
    assert dev.identity() == tuple(TOPOLOGY[:4])
    fake.rows[3] = (10, "Virtual core XTEST keyboard", 4, 3, True)  # our endpoint replaced
    with pytest.raises(m.X11DeviceError, match="topology_changed"):
        dev.key(38, True)
    assert not any(c[0] == "key" for c in fake.calls)


def test_hierarchy_event_recounts_the_seat_and_poisons_only_for_endpoints(native):
    fake, dev = native
    fake.add_event(6, 11)
    assert dev.physical_events() == [] and not dev._invalidated
    fake.rows[3] = (10, "Virtual core XTEST keyboard", 4, 3, True)
    fake.add_event(6, 11)
    with pytest.raises(m.X11DeviceError, match="topology_changed"):
        dev.physical_events()
    assert dev._invalidated
    with pytest.raises(m.X11DeviceError, match="topology_changed"):
        dev.key(38, False)


def test_raw_motion_edge_kept_and_own_motion_ignored(native):
    fake, dev = native
    fake.add_event(5, 17, 0)
    fake.add_event(7, 17, 0)
    assert dev.physical_events(include_motion=True) == [("motion", 0, True)]
    assert dev.physical_events(include_motion=True) == []
    assert dev.physical_seen


