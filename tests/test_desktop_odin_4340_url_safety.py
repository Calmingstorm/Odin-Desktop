"""Odin 4.33.0 (PR #835) on Desktop: URL fetches also refuse multicast and reserved addresses.

Odin's own suite has no case for this one-line hardening; these pin it on Desktop's engine. No
name is resolved: every URL names its address.
"""
import pytest

from src.tools.url_safety import _is_ip_blocked, is_url_blocked

# Global by Python's definition, so the earlier check (`not is_global`) let them through.
MULTICAST = ["224.0.0.251", "239.255.255.250", "ff0e::1"]


@pytest.mark.parametrize("address", MULTICAST)
def test_multicast_addresses_are_refused(address):
    assert _is_ip_blocked(address)
    host = f"[{address}]" if ":" in address else address
    assert is_url_blocked(f"http://{host}/feed.mp3", resolve_dns=False)


def test_reserved_space_is_refused():
    assert _is_ip_blocked("240.0.0.1")
    assert is_url_blocked("http://240.0.0.1/clip.wav", resolve_dns=False)


@pytest.mark.parametrize("address", ["8.8.8.8", "2001:4860:4860::8888"])
def test_public_unicast_addresses_still_pass(address):
    assert not _is_ip_blocked(address)
    host = f"[{address}]" if ":" in address else address
    assert not is_url_blocked(f"https://{host}/clip.wav", resolve_dns=False)
