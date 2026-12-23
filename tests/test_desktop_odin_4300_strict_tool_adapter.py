"""Strict adapter fixtures, with no endpoint or desktop input."""

import copy

import pytest

from src.llm.strict_tool_adapter import compile_catalog
from src.tools.defs.computer import computer_definitions
from src.tools.registry import get_tool_definitions


def _wire_args(adapter, name, specified):
    """Populate omitted wire optionals using their request-local null branch."""
    props = next(
        wire["parameters"]["properties"] for wire in adapter.wire_tools if wire["name"] == name
    )
    result = dict(specified)
    for key in props:
        result.setdefault(key, None)
    if name == "validate_action":
        schema = props["checks"]["items"]["properties"]
        for check in result["checks"]:
            for key in schema:
                check.setdefault(key, None)
    return result


def test_catalog_strict_and_request_local():
    catalog = get_tool_definitions() + computer_definitions()
    original = copy.deepcopy(catalog)
    adapter = compile_catalog(catalog)
    assert catalog == original
    assert len(adapter.wire_tools) == len(catalog)
    assert all(wire["strict"] is True for wire in adapter.wire_tools)
    computer = adapter.wire_tools[-1]["parameters"]
    assert "anyOf" not in computer
    branches = computer["properties"]["payload"]["anyOf"]
    assert len(branches) == 20
    operations = [branch["properties"]["operation"]["const"] for branch in branches]
    assert operations.count("activate_window") == operations.count("open_app") == 1
    assert operations.count("click") == 2  # Region and point are still independent shapes.
    key_branch = next(
        branch for branch in computer["properties"]["payload"]["anyOf"]
        if branch["properties"]["operation"]["const"] == "key"
    )
    assert "pattern" not in key_branch["properties"]["key"]


def _computer_wire(adapter, operation, specified):
    branches = next(w["parameters"] for w in adapter.wire_tools if w["name"] == "computer_act")
    branch = next(
        b for b in branches["properties"]["payload"]["anyOf"]
        if b["properties"]["operation"]["const"] == operation
        and (operation not in {"click", "double_click", "right_click", "middle_click"}
             or ("region" in b["properties"]) == ("region" in specified))
    )
    args = {
        "session_id": "s", "generation": 1, "consent_generation": 1,
        "source_id": "src", "source_revision": 1,
        "action_id": "unique", "observation_id": "observed", "operation": operation,
        **specified,
    }

    def populate(fields, data):
        result = {name: data.get(name) for name in fields["properties"]}
        for name, value in list(result.items()):
            child = fields["properties"][name]
            if isinstance(value, dict) and "properties" in child:
                result[name] = populate(child, value)
            elif name == "steps" and isinstance(value, list):
                options = child["items"]["anyOf"]
                result[name] = [populate(next(
                    b for b in options if b["properties"]["operation"]["const"] == step["operation"]
                ), step) for step in value]
            elif name == "strokes" and isinstance(value, list):
                result[name] = [populate(child["items"], stroke) for stroke in value]
        return result

    populated = populate(branch, args)
    # Do not hide forbidden coordinates/fields while constructing invalid probes.
    populated.update({key: value for key, value in args.items() if key not in populated})
    return {"payload": populated}


def test_computer_branch_normalization_and_pre_effect_tripwire():
    adapter = compile_catalog(computer_definitions())
    focus = _computer_wire(adapter, "focus", {"x": 1, "y": 2,
        "expect": {"type": "visual_change"}})
    assert adapter.accept("computer_act", focus)["expect"] == {"type": "visual_change"}
    with pytest.raises(ValueError):
        adapter.accept("computer_act", _computer_wire(adapter, "focus", {
            "x": 1, "y": 2, "expect": {"type": "pointer_at"}}))

    click = _computer_wire(adapter, "click", {"x": 3, "y": 4,
        "expect": {"type": "visual_change"}})
    assert adapter.accept("computer_act", click)["x"] == 3
    region = {"x": 3, "y": 4, "width": 10, "height": 10}
    assert adapter.accept("computer_act", _computer_wire(adapter, "click", {
        "region": region, "expect": {"type": "visual_change"}}))["region"] == region
    for changes in ({"x": 3, "region": region}, {"x": 3}, {"points": [[1, 2], [3, 4]]}):
        with pytest.raises(ValueError):
            adapter.accept("computer_act", _computer_wire(adapter, "click", {
                "expect": {"type": "visual_change"}, **changes}))

    sequence = _computer_wire(adapter, "sequence", {"steps": [
        {"action_id": "step", "operation": "click", "x": 1, "y": 2,
         "expect": {"type": "visual_change"}},
    ]})
    assert adapter.accept("computer_act", sequence)["steps"][0]["x"] == 1
    strokes = _computer_wire(adapter, "strokes", {"strokes": [
        {"action_id": "stroke", "points": [[1, 1], [2, 2]], "duration": 0.1},
    ]})
    assert len(adapter.accept("computer_act", strokes)["strokes"]) == 1
    bad_step = _computer_wire(adapter, "sequence", {"steps": [
        {"action_id": "step", "operation": "drag", "points": [[1, 2]],
         "duration": 0.1, "expect": {"type": "visual_change"}},
    ]})
    with pytest.raises(ValueError):
        adapter.accept("computer_act", bad_step)
    bad_stroke = _computer_wire(adapter, "strokes", {"strokes": [
        {"action_id": "stroke", "points": [[1, 1], [2, 2]],
         "duration": 0.1, "modifiers": ["shift", "shift"]},
    ]})
    with pytest.raises(ValueError):
        adapter.accept("computer_act", bad_stroke)
    duplicate_modifiers = _computer_wire(adapter, "drag", {
        "points": [[1, 1], [2, 2]], "duration": 0.1,
        "modifiers": ["ctrl", "ctrl"], "expect": {"type": "visual_change"},
    })
    with pytest.raises(ValueError):
        adapter.accept("computer_act", duplicate_modifiers)
    key_repeat = _computer_wire(adapter, "key", {
        "key": "ctrl+ctrl+a", "expect": {"type": "visual_change"},
    })
    with pytest.raises(ValueError):
        adapter.accept("computer_act", key_repeat)


