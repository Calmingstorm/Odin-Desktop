"""Odin 4.41.0's tests/test_computer_actions_r4.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

def assert_drag_raster_verified(result, *, path_changed=False):
    """A drag can verify the bound visual change, never a semantic mark."""
    assert result["status"] == "verified"
    assert result["execution"] == {"sent": True, "injected": True, "released": True}
    verification = result["verification"]
    assert verification["type"] == "visual_change"
    assert verification["status"] == "satisfied"
    assert verification["method"] == "raster_digest_after_release"
    assert verification["scope"] == "raster_change_only"
    assert verification["target_application_matches"] is True
    assert verification["semantic_mark_verified"] is False
    assert bool(verification["path_evidence"]["path_changed_pixels"]) is path_changed
