"""Desktop audit additions since Odin 4.37.0, including 4.46.1's X11 refusal."""

import hashlib

from src.computer.error_guidance import _AUDIT_REASON_CODES, audit_reason_code


def test_only_reviewed_desktop_codes_extend_the_previous_vocabulary():
    additions = {
        "open_app_preflight_refused",
        "app_started_window_not_located",
        "app_window_unfocused",
        "detail_focused_window_unavailable",
        "libxkbcommon_x11_missing",
    }
    previous = _AUDIT_REASON_CODES - additions
    assert hashlib.sha256("\n".join(sorted(previous)).encode()).hexdigest() == (
        "05a251474b52e2541cd816145dd42fef5caff251d78b23f60e927259b5d3fb01"
    )
    for reason in additions:
        assert audit_reason_code(reason) == reason
        assert audit_reason_code(f"{reason}: private title") == "computer_rejected"
