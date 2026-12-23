"""Odin 4.41.0's connection test (#916) in the Mac's own body, run on any system.

``macos_desktop.host_test`` replaces Odin's for a Mac. These are the Linux cases of
test_desktop_host_enrollment_lifecycle.py, answered by that body.
"""
from __future__ import annotations

import pytest

from src.desktop.platform import macos_desktop
from src.tools.hosts import HostEnrollmentManager
from tests.test_desktop_host_enrollment_lifecycle import (  # noqa: F401 (the Linux cases)
    test_a_banner_is_never_a_changed_host_key,
    test_a_changed_host_key_is_recognized_and_explained,
    test_platform_is_the_probes_own_line,
    test_the_real_probe_is_found_after_a_banner,
)


@pytest.fixture(autouse=True)
def on_a_mac(monkeypatch):
    monkeypatch.setattr(HostEnrollmentManager, "_test", macos_desktop.host_test)
