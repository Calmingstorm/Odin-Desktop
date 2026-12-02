"""Measured effect behavior, without depending on an operator's desktop."""

from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from src.computer.effects import stroke_effect
from src.computer.runtime.x11_appearance import appearance_transition


def png(draw=None, size=(200, 150)):
    image = Image.new("RGB", size, "white")
    if draw:
        draw(ImageDraw.Draw(image))
    stream = BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


def raster_result():
    return {
        "status": "verified",
        "execution": {"injected": True, "released": True},
        "verification": {"status": "satisfied", "target_application_matches": True},
    }


def native_transition(kind="dialog", *, prior=0, complete=True):
    process = {"pid": 100, "start_ticks": 50}
    before = {
        "window": 10,
        "window_kind": "normal",
        "process": process,
        "topology": {"root": 2},
        "transient_chain": [],
    }
    after = {
        **before,
        "window": 20,
        "window_kind": kind,
        "modal": True,
        "modal_kind": "safe_application",
        "transient_chain": [10],
        "transient_processes": [process],
    }
    old = {
        "root": 2,
        "process": process,
        "target": 10,
        "complete": complete,
        "windows": [[2, 2], [10, 2], [20, prior]],
    }
    new = {**old, "target": 20, "windows": [[2, 2], [10, 2], [20, 2]]}
    return old, new, before, after


def unfocused_popup_transition(prior=None, *, listed=(30,), before_menus=()):
    """A Qt combo list: focus stays on the main window while the popup maps."""
    process = {"pid": 100}
    scope = {"window": 10, "window_kind": "normal", "process": process,
             "topology": {"root": 2}, "transient_chain": []}
    old = {"root": 2, "process": process, "target": 10, "complete": True,
           "windows": [[2, 2], [10, 2]] + ([[30, prior]] if prior is not None else []),
           "menus": list(before_menus)}
    new = {**old, "windows": [[2, 2], [10, 2], [30, 2]], "menus": list(listed)}
    return old, new, scope, dict(scope)


@pytest.mark.parametrize("prior", [None, 0])
def test_unfocused_same_process_menu_popup_is_a_menu_appearance(prior):
    assert appearance_transition(*unfocused_popup_transition(prior)) == {
        "method": "native_complete_map_inventory_transition",
        "kind": "menu",
        "appeared": True,
    }


@pytest.mark.parametrize("case", ["already_open", "not_a_menu", "unviewable", "malformed"])
def test_popup_without_new_menu_evidence_is_not_an_appearance(case):
    args = {
        "already_open": dict(prior=2, before_menus=(30,)),
        "not_a_menu": dict(listed=()),
        "unviewable": dict(prior=1),
        "malformed": dict(listed=(31,)),
    }[case]
    transition = appearance_transition(*unfocused_popup_transition(**args))
    assert transition["appeared"] is False and transition["kind"] == "normal"


def receipt(transition):
    source = SimpleNamespace(source_id="source", source_revision=1, consent_generation=1)
    raw = {
        "status": "executed",
        "injected": True,
        "released": True,
        "postcondition": {
            "type": "visual_change",
            "status": "observed",
            "method": "raster_digest_after_release",
            **vars(source),
            "target_application_matches": True,
            "actual": {"before_sha256": "a" * 64, "after_sha256": "b" * 64},
            "transition": transition,
        },
    }
    return raw, SimpleNamespace(source=source)


def test_short_path_continues_for_final_visual_review():
    # A dot or dash cannot be told from a cursor repaint: it no longer ends the
    # plan, but stays explicitly unverified for the plan's final visual review.
    result = raster_result()
    stroke_effect(
        result,
        {"operation": "polyline", "points": [[20, 50], [21, 50]] * 20},
        png(),
        png(lambda d: d.line([(20, 50), (21, 50)], fill="red", width=5)),
        binding_matches=True,
    )
    evidence = result["verification"]["path_evidence"]
    assert evidence["continuation_supported"] is True
    assert evidence["short_stroke_unverified"] is True
    assert result["verification"]["semantic_mark_verified"] is False


def test_short_path_with_broad_change_does_not_continue():
    result = raster_result()
    stroke_effect(
        result,
        {"operation": "polyline", "points": [[20, 50], [30, 50]]},
        png(),
        png(lambda d: d.rectangle((0, 0, 199, 149), fill="red")),
        binding_matches=True,
    )
    assert result["verification"]["path_evidence"]["continuation_supported"] is False
