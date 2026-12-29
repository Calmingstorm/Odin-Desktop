"""Odin 4.46.1 host validation now accepts Windows as a remote system."""

import pytest

from src.tools.hosts import HostTrustError
from src.tools.hosts.control import validate_host_details


def test_validate_host_details_accepts_clean_values_and_rejects_unsafe_input():
    details = validate_host_details(
        " build-1 ",
        {
            "address": " 192.0.2.9 ",
            "ssh_user": " deploy ",
            "os": "MACOS",
            "port": 2222,
            "description": " builder ",
            "enabled": 0,
            "trust_mode": "CA",
        },
    )
    assert details["alias"] == "build-1"
    assert details["address"] == "192.0.2.9"
    assert details["ssh_user"] == "deploy"
    assert details["os"] == "macos"
    assert details["port"] == 2222
    assert details["enabled"] is False
    assert details["trust_mode"] == "ca"

    remote = {"address": "example.invalid", "os": "windows"}
    assert validate_host_details("build", remote)["os"] == "windows"
    for alias, body in (
        ("-bad", {}),
        ("build", {"address": "host name"}),
        ("build", {"address": "example.invalid", "ssh_user": "-root"}),
        ("build", {"address": "example.invalid", "os": "beos"}),
        ("build", {"address": "example.invalid", "port": True}),
        ("build", {"address": "example.invalid", "trust_mode": "none"}),
    ):
        with pytest.raises(HostTrustError):
            validate_host_details(alias, body)
