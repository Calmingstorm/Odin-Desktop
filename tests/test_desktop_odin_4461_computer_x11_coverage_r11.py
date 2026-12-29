"""Odin 4.46.1 distinguishes missing XKB from other library loader failures."""

import ctypes as C  # noqa: N812 - conventional ctypes ABI alias
from unittest.mock import Mock

import pytest

from src.computer.runtime import x11_owned_device as m


@pytest.mark.parametrize("error,missing", [
    (OSError(), True),
    (OSError("libxkbcommon-x11.so.0: cannot open shared object file: No such file or directory"),
     True),
    (OSError("libother.so: cannot open shared object file: No such file or directory"), False),
    (OSError("libxkbcommon-x11.so.0: cannot open shared object file: Permission denied"), False),
    (OSError("libxkbcommon-x11.so.0: undefined symbol: private"), False),
])
def test_only_missing_xkb_x11_names_the_package(monkeypatch, error, missing):
    from src.computer.runtime.x11_guardian import safe_reason

    def cdll(name):
        if name == "libxkbcommon-x11.so.0":
            raise error
        return Mock()

    monkeypatch.setattr(C, "CDLL", cdll)
    with pytest.raises(m.X11DeviceError) as exc:
        m._endpoint_keymap(123, 55)
    expected = "libxkbcommon_x11_missing" if missing else "injected_keyboard_mapping_unavailable"
    assert safe_reason(str(exc.value)) == expected
