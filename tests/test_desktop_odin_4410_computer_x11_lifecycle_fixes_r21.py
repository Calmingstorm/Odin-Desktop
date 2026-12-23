"""Odin 4.41.0's tests/test_computer_x11_lifecycle_fixes_r21.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

from types import SimpleNamespace

import pytest

from src.computer.runtime import x11_app_scope
from tests.test_computer_x11_app_scope_r5 import Display


def text_property(value, encoding):
    return SimpleNamespace(format=8, bytes_after=0, value=value, property_type=encoding)


@pytest.fixture
def native(monkeypatch):
    display = Display()
    # Real GetProperty replies declare a type, including legacy STRING.
    display.target.props["WM_CLASS"] = text_property(b"xed\0Xed\0", "STRING")
    display.target.props["WM_NAME"] = text_property(b"Untitled", "STRING")
    monkeypatch.setattr(
        x11_app_scope, "_process_identity", lambda pid: {"pid": pid, "start_ticks": 101}
    )
    checker = x11_app_scope.AppScope(display)
    monitor = SimpleNamespace(x=0, y=0, width=800, height=600)
    return display, checker, monitor


@pytest.mark.parametrize(
    "name,value,encoding",
    [
        ("_NET_WM_NAME", b"Caf\xe9", "UTF8_STRING"),
        ("WM_NAME", b"Caf\xe9", "UTF8_STRING"),
        ("WM_NAME", b"\x1b$)B\xa4\xa2", "COMPOUND_TEXT"),
        ("_NET_WM_NAME", b"title", "STRING"),
    ],
)
def test_title_encoding_is_not_guessed_or_lossily_decoded(native, name, value, encoding):
    display, checker, monitor = native
    if name == "WM_NAME":
        fallback = ""
    else:
        fallback = "Untitled"
    display.target.props[name] = text_property(value, encoding)
    binding, reason = checker.inspect(monitor)
    assert reason is None and binding["focused"] is True
    assert checker._metadata(display.target)[0] == fallback
    assert checker.assert_snapshot(binding, monitor, display.pointer) == binding
