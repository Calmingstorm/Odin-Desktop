"""Frozen replay restoration approved by Claude, review of #35, round 2.

Only the documentation import and five retired/one added builtin rows change,
plus (Desktop 1.1.1) Odin v4.16.0's own two edits to this file: _populate_wire
selects a payload-union branch by an "action" const as well as "operation", and
the manage_process row supplies {"payload": ...}, its per-action strict wire; and
(Desktop 1.10.0) Odin v4.27.0's own two edits: double_click and middle_click take a
point instead of a region, and each computer_session row supplies its per-operation
payload contract; and (Desktop 1.13.0) Odin v4.38.0's own two edits: rows for
activate_window and open_app, which a sequence step cannot be.
The catalog equality assertion and every other assertion remain unchanged.
No tool handler, live endpoint, desktop input or owner admission is involved.
"""
# ruff: noqa: E501
from __future__ import annotations

import ast
import copy
import hashlib
import json
import sys
from types import ModuleType

from scripts.maintenance.fixture_corpus import corpus, dump, frozen_source, register_module

PATH = "tests/test_codex_replay_matrix.py"
SOURCE_SHA256 = "eed93185f30efd619bafbfb1fd0f2d7bcac1eda96879b50214cfc1f8f5585256"
BEFORE_SHA256 = "42e493c48ee7f8eadebcd6df64c7d0ee3371ea61bbd739a85869855d7f404126"
AFTER_SHA256 = "d4c875dc0b31819aaca8ed6cb0f5fec4fc99df5b984b5b28d4c5154649a8cf6b"
AFTER_SOURCE = (
    "from src.tools.registry import "
    "get_documentation_tool_definitions as get_tool_definitions"
)
POPULATE_WIRE_BEFORE_SHA256 = "c128cc760bda4410dbe803da97425014ced5552290d4f9c01a7f459a88c876d2"
POPULATE_WIRE_AFTER_SHA256 = "d723508da3b8eec4903a9e1e4624a3a1d50fa82abfd153814af3e48088f5edef"
POPULATE_WIRE_SOURCE = 'def _populate_wire(schema, supplied):\n    """Populate wire-only optionals recursively, retaining false/zero/empty."""\n    if supplied is None or supplied == OMITTED:\n        return deepcopy(supplied)\n    if "anyOf" in schema:\n        branches = schema["anyOf"]\n        # Per-case payload unions select their branch by a const: computer_act\'s\n        # "operation", manage_process\'s "action".\n        selector = next((\n            key for key in ("operation", "action")\n            if isinstance(supplied, dict) and key in supplied and any(\n                b.get("properties", {}).get(key, {}).get("const") is not None for b in branches\n            )\n        ), None)\n        if selector is not None:\n            schema = next(\n                b for b in branches\n                if b.get("properties", {}).get(selector, {}).get("const") == supplied[selector]\n            )\n        else:\n            kinds = [(dict, "object"), (list, "array"), (bool, "boolean"),\n                     (int, "integer"), (float, "number"), (str, "string")]\n            kind = next(label for cls, label in kinds if isinstance(supplied, cls))\n            schema = next(\n                b for b in branches\n                if b.get("type") in (kind, "number" if kind == "integer" else kind) or "anyOf" in b\n            )\n        return _populate_wire(schema, supplied)\n    if isinstance(supplied, dict) and "properties" in schema:\n        return {\n            k: _populate_wire(child, supplied[k]) if k in supplied else (\n                deepcopy(OMITTED) if any(\n                    "__odin_omitted__" in branch.get("properties", {})\n                    for branch in child.get("anyOf", [])\n                ) else None\n            )\n            for k, child in schema["properties"].items()\n        }\n    if isinstance(supplied, list) and "items" in schema:\n        return [_populate_wire(schema["items"], item) for item in supplied]\n    return deepcopy(supplied)'
CASES_BEFORE_SHA256 = "b22ea6fcd27874e3bd5e451a8011a1592ff75c51590aa356174d6ccfba3e197d"
CASES_AFTER_SHA256 = "e151540d2c8add211332ae8dd78388c92d29ae1fed70091974959884fe7a6762"
CASES_SOURCE = 'cases = [\n    _case("builtin-" + name, name, expected,\n          supplied={"payload": expected} if name == "manage_process" else None)\n    for name, expected in BUILTIN_INPUTS.items()\n]'
OPERATIONS_BEFORE_SHA256 = "6107e5538c298d83fea37824482e1a72bfbd1b1a3c4194eb97e9b71621a93f35"
OPERATIONS_AFTER_SHA256 = "0d480cb6a9e02ebfbd460a80b5f7d786c2a7f0d3ec823845e0936f0dcb37f48f"
OPERATIONS_SOURCE = 'OPERATIONS = {\n    "focus": {"x": 0, "y": 0, "expect": EXPECT},\n    "activate_window": {"window_choice": "ab" * 16, "expect": EXPECT},\n    "open_app": {"desktop_id": "org.example.Editor.desktop", "expect": EXPECT},\n    "click": {"x": 0, "y": 0, "count": 1, "modifiers": [], "expect": EXPECT},\n    "double_click": {"x": 0, "y": 0, "expect": EXPECT},\n    "right_click": {"x": 0, "y": 1, "expect": EXPECT},\n    "middle_click": {"x": 1, "y": 0, "expect": EXPECT},\n    "scroll": {\n        "x": 0, "y": 0, "direction": "down", "count": 1, "modifiers": ["shift"], "expect": EXPECT,\n    },\n    "type": {"text": "quoted \\"雪\\"\\nline", "expect": EXPECT},\n    "key": {"key": "ctrl+shift+s", "expect": EXPECT},\n    "drag": {\n        "points": [[0, 0], [10, 10]], "duration": 0, "modifiers": ["shift"], "expect": EXPECT,\n    },\n    "polyline": {"points": [[0, 0], [10, 10], [20, 0]], "duration": 0.5, "expect": EXPECT},\n    "replace_field": {\n        "text": "", "target": "field",\n        "expect": {"type": "field_text_equals", "target": "field", "text": ""},\n    },\n    "replace_field_pixels": {"text": "", "region": REGION, "expect": EXPECT},\n    "sequence": {"steps": [\n        {"action_id": "step", "operation": "click", "x": 0, "y": 0, "expect": EXPECT},\n    ]},\n    "strokes": {"strokes": [\n        {"action_id": "one", "points": [[0, 0], [10, 10]], "duration": 0, "modifiers": []},\n        {"action_id": "two", "points": [[20, 0], [30, 10]], "duration": 0.5,\n         "modifiers": ["shift"]},\n    ]},\n}'
SESSION_CASES_BEFORE_SHA256 = "b1f0197a27deae5d649c8ac88f07879d6dc9c0fc3aadcafffb3900a991e3da09"
SESSION_CASES_AFTER_SHA256 = "5fda4c6f829feb77c11ae1557bbe3daa7a5589969c664107017a959d4f253eb5"
SESSION_CASES_SOURCE = 'for operation in ("start", "inventory_targets", "status", "stop", "pause", "resume",\n                  "reconcile", "cancel", "close", "export"):\n    # Session calls are per-operation payload contracts, like computer_act.\n    expected = {"operation": operation}\n    if operation not in {"start", "inventory_targets"}:\n        expected |= {"session_id": "s", "generation": 1}\n    if operation == "export":\n        expected["name"] = "result"\n    cases.append(_case("session-" + operation, "computer_session", expected,\n                       supplied={"payload": expected}))'
SEQUENCE_CASES_BEFORE_SHA256 = "ff9eb4eda1f3d2f53754edea03fd10091442b436e5d5c2efa8ef4845756313e9"
SEQUENCE_CASES_AFTER_SHA256 = "b90d9cb54f36c2f64efd1b4fe2c338fd22a2ed17e9925485bc82ae6aec03f43a"
SEQUENCE_CASES_SOURCE = 'for operation, fields in OPERATIONS.items():\n    if operation in {\n        "focus", "activate_window", "open_app", "replace_field_pixels", "sequence", "strokes",\n    }:\n        continue\n    expected = COMMON | {"operation": "sequence", "steps": [\n        {"action_id": "step", "operation": operation} | fields,\n    ]}\n    cases.append(_case("sequence-" + operation, "computer_act", expected,\n                       supplied={"payload": expected}))'
SETUP_HUNKS = (
    (22, 0, BEFORE_SHA256, AFTER_SHA256, AFTER_SOURCE),
    (145, 0, POPULATE_WIRE_BEFORE_SHA256, POPULATE_WIRE_AFTER_SHA256, POPULATE_WIRE_SOURCE),
    (216, 0, OPERATIONS_BEFORE_SHA256, OPERATIONS_AFTER_SHA256, OPERATIONS_SOURCE),
    (248, 4, CASES_BEFORE_SHA256, CASES_AFTER_SHA256, CASES_SOURCE),
    (253, 4, SESSION_CASES_BEFORE_SHA256, SESSION_CASES_AFTER_SHA256, SESSION_CASES_SOURCE),
    (260, 4, SEQUENCE_CASES_BEFORE_SHA256, SEQUENCE_CASES_AFTER_SHA256, SEQUENCE_CASES_SOURCE),
)
# (symbol, operation, kind) per hunk, for evidence only.
HUNK_EVIDENCE = (
    ("<module>", "documentation_catalog_import", "statement"),
    ("_populate_wire", "odin_4_16_payload_union_branch_by_action_const", "function"),
    ("OPERATIONS", "odin_4_27_point_clicks_and_4_38_window_and_app_operations", "statement"),
    ("_cases", "odin_4_16_manage_process_payload_case", "statement"),
    ("_cases", "odin_4_27_session_payload_contracts", "statement"),
    ("_cases", "odin_4_38_no_window_or_app_operation_inside_a_sequence", "statement"),
)
REVIEW_AUTHORITY = "Claude, review of #35, round 2"
# The two Odin v4.16.0 hunks above: Claude, Desktop 1.1.1, reviewed with the PR by Odin.
# The two Odin v4.27.0 hunks (OPERATIONS, the session cases): Claude, Desktop 1.10.0.
# Odin v4.38.0's two rows in OPERATIONS and the sequence loop: Claude, Desktop 1.13.0.
HUNK_AUTHORITY = ("Odin v4.16.0, v4.27.0 and v4.38.0 test edits mirrored for Desktop 1.1.1, "
                  "1.10.0 and 1.13.0")
# Odin v4.33.0's matrix row for analyze_audio (PR #835), after analyze_image as in Odin's matrix:
# Claude, Desktop 1.11.0.
AUDIO_INPUT_SOURCE = '{"url": URL, "start_s": 0, "end_s": 2, "question": "Describe the sound"}'
REMOVED = frozenset({"purge_messages", "set_permission", "read_channel", "add_reaction", "create_poll"})
NEW_INPUT = {"limit": 10}
SOUND_INPUTS = {
    "generate_audio": {"description": "fixture", "seconds": 1.5, "post": False,
                       "sections": [{"description": "fixture", "start": 0, "end": 1.5}]},
    "audio_library": {"action": "voices", "search": "fixture"},
}
MATRIX_BEFORE_SHA256 = "96af24f8e2b4f7d499fa0c8c7f0b8fa77600552871bc1109b85169e8ae736c43"
MATRIX_AFTER_SHA256 = "cb40d035476b9b293517e3f915a12830a00b288ce1828237721578333acd728a"
CORPUS_SELECTIONS = {"test_codex_replay_matrix": None}
CORPUS_EXCLUSIONS = {}
PARAMETER_RETIREMENTS = {
    "test_codex_replay_matrix": {
        "test_emitted_replayed_matrix": [
            "builtin-add_reaction", "builtin-create_poll", "builtin-purge_messages",
            "builtin-read_channel", "builtin-set_permission",
        ],
    },
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def _paths(node, path=()):
    yield path, node
    for field, value in ast.iter_fields(node):
        if isinstance(value, list):
            for index, child in enumerate(value):
                if isinstance(child, ast.AST):
                    yield from _paths(child, (*path, field, index))
        elif isinstance(value, ast.AST):
            yield from _paths(value, (*path, field))


def _put(tree, path, replacement):
    target = tree
    for part in path[:-1]:
        target = target[part] if isinstance(part, int) else getattr(target, part)
    if isinstance(path[-1], int):
        target[path[-1]] = replacement
    else:
        setattr(target, path[-1], replacement)


def _matrix(tree, expected_hash):
    matches = [(p, n) for p, n in _paths(tree)
               if isinstance(n, ast.Assign)
               and any(isinstance(t, ast.Name) and t.id == "BUILTIN_INPUTS" for t in n.targets)]
    if len(matches) != 1 or digest(dump(matches[0][1]).encode()) != expected_hash:
        raise ValueError("Codex exact approved input matrix hash mismatch")
    return matches[0]


def _desktop_matrix(original):
    _, before = _matrix(original, MATRIX_BEFORE_SHA256)
    after = copy.deepcopy(before)
    pairs = [(k, v) for k, v in zip(after.value.keys, after.value.values, strict=True)
             if ast.literal_eval(k) not in REMOVED]
    after.value.keys = [k for k, _ in pairs] + [ast.Constant("read_conversation")]
    after.value.values = [v for _, v in pairs] + [ast.parse(repr(NEW_INPUT), mode="eval").body]
    at = [ast.literal_eval(k) for k in after.value.keys].index("analyze_image") + 1
    after.value.keys.insert(at, ast.Constant("analyze_audio"))
    after.value.values.insert(at, ast.parse(AUDIO_INPUT_SOURCE, mode="eval").body)
    at = [ast.literal_eval(k) for k in after.value.keys].index("generate_image") + 1
    after.value.keys[at:at] = [ast.Constant(name) for name in SOUND_INPUTS]
    after.value.values[at:at] = [ast.parse(repr(v), mode="eval").body for v in SOUND_INPUTS.values()]
    if digest(dump(after).encode()) != MATRIX_AFTER_SHA256:
        raise ValueError("Codex exact approved input matrix hash mismatch")
    return after


def verify(original, adapted):
    """Reverse every exact approved delta, protecting every other source node."""
    if corpus(original) != corpus(adapted):
        raise ValueError("Codex assertion/signature/decorator/parameter corpus drift")
    restored = copy.deepcopy(adapted)
    for line, column, before_hash, after_hash, _ in SETUP_HUNKS:
        matches = [(p, n) for p, n in _paths(original)
                   if getattr(n, "lineno", None) == line
                   and getattr(n, "col_offset", None) == column
                   and digest(dump(n).encode()) == before_hash]
        if len(matches) != 1:
            raise ValueError("Codex original setup hunk must match exactly once")
        path, before = matches[0]
        matches = [(p, n) for p, n in _paths(adapted)
                   if p == path and digest(dump(n).encode()) == after_hash]
        if len(matches) != 1:
            raise ValueError("Codex adapted setup hunk hash mismatch")
        _put(restored, path, copy.deepcopy(before))
    matrix_path, matrix_before = _matrix(original, MATRIX_BEFORE_SHA256)
    adapted_path, matrix_after = _matrix(adapted, MATRIX_AFTER_SHA256)
    if adapted_path != matrix_path or dump(matrix_after) != dump(_desktop_matrix(original)):
        raise ValueError("Codex exact approved input matrix hash mismatch")
    _put(restored, matrix_path, copy.deepcopy(matrix_before))
    if dump(restored) != dump(original):
        raise ValueError("Codex complete AST reverse replay failed")
    return True


def adapt(source=None, *, hunks=SETUP_HUNKS):
    source = frozen_source(PATH) if source is None else source
    if digest(source) != SOURCE_SHA256:
        raise ValueError("Codex frozen source bytes changed")
    if hunks != SETUP_HUNKS:
        raise ValueError("Codex setup hunks differ from exact admitted allowlist")
    original = ast.parse(source, filename=PATH)
    tree = copy.deepcopy(original)
    for line, column, before_hash, after_hash, replacement in hunks:
        matches = [(p, n) for p, n in _paths(original)
                   if getattr(n, "lineno", None) == line
                   and getattr(n, "col_offset", None) == column
                   and digest(dump(n).encode()) == before_hash]
        if len(matches) != 1:
            raise ValueError("Codex setup hunk must match exactly once")
        path, before = matches[0]
        after = ast.parse(replacement).body[0]
        if digest(dump(after).encode()) != after_hash:
            raise ValueError("Codex replacement hunk hash mismatch")
        _put(tree, path, ast.copy_location(after, before))
    matrix_path, matrix_before = _matrix(original, MATRIX_BEFORE_SHA256)
    _put(tree, matrix_path, ast.copy_location(_desktop_matrix(original), matrix_before))
    ast.fix_missing_locations(tree)
    verify(original, tree)
    return original, tree


def load(namespace):
    original, tree = adapt()
    module = ModuleType("step8_review_codex_frozen_test_codex_replay_matrix")
    module.__file__ = PATH
    # dataclass's lookup requires its defining module to exist in sys.modules.
    sys.modules[module.__name__] = module
    try:
        exec(compile(tree, PATH, "exec"), module.__dict__)
    except BaseException:
        sys.modules.pop(module.__name__, None)
        raise
    module.adapter.__module__ = namespace["__name__"]
    namespace["adapter"] = module.adapter
    register_module(namespace, module, prefix="test_codex_replay_matrix")
    return module, original, tree


def evidence(module, original, tree):
    """Exact case/parameter dispositions and preserved assertions, not qualification."""
    inherited = corpus(original)
    expected = set(module.BUILTIN_INPUTS)
    documentation = {tool["name"] for tool in module.get_tool_definitions()}
    cases = module.CASES
    _, original_matrix = _matrix(original, MATRIX_BEFORE_SHA256)
    original_inputs = eval(compile(ast.Expression(original_matrix.value), PATH, "eval"), module.__dict__)
    original_cases = [module._case("builtin-" + name, name, expected)
                      for name, expected in original_inputs.items()]
    original_cases.extend(c for c in cases if not c.label.startswith("builtin-"))
    dispositions = []
    for case in original_cases:
        retired = case.name in REMOVED
        # The Odin v4.16.0 _cases hunk supplies this row as its per-action payload union.
        payload_row = case.name == "manage_process"
        dispositions.append({
            "label": case.label, "tool": case.name,
            "disposition": "retired" if retired else "retained",
            "reason": ("removed-by-design Desktop tool" if retired
                       else "assertions unchanged; supplied as its per-action payload union "
                            "(Odin v4.16.0 hunk)" if payload_row
                       else "unchanged case and assertions"),
            "supplied": {"payload": case.expected} if payload_row else case.supplied,
            "expected": case.expected,
            "error": case.error, "literal": case.literal,
            "parameters": [{"path": path, "disposition": "retired" if retired else "retained"}
                           for path in ("chat", "agent")],
        })
    dispositions.append({
        "label": "builtin-read_conversation", "tool": "read_conversation", "disposition": "added",
        "reason": "real Desktop documentation-catalog input; strict normalization and exact SSE/history replay",
        "supplied": NEW_INPUT, "expected": NEW_INPUT, "error": False, "literal": None,
        "parameters": [{"path": path, "disposition": "added"} for path in ("chat", "agent")],
    })
    audio_input = eval(compile(ast.parse(AUDIO_INPUT_SOURCE, mode="eval"), PATH, "eval"),
                       module.__dict__)
    dispositions.append({
        "label": "builtin-analyze_audio", "tool": "analyze_audio", "disposition": "added",
        "reason": "Odin v4.33.0's own matrix row for the new built-in (PR #835)",
        "supplied": audio_input, "expected": audio_input, "error": False, "literal": None,
        "parameters": [{"path": path, "disposition": "added"} for path in ("chat", "agent")],
    })
    for name, value in SOUND_INPUTS.items():
        dispositions.append({
            "label": "builtin-" + name, "tool": name, "disposition": "added",
            "reason": "Odin 4.44 Sound matrix row",
            "supplied": value, "expected": value, "error": False, "literal": None,
            "parameters": [{"path": path, "disposition": "added"} for path in ("chat", "agent")],
        })
    return {
        "path": PATH,
        "source_sha256": SOURCE_SHA256,
        "original_ast_sha256": digest(dump(original).encode()),
        "adapted_ast_sha256": digest(dump(tree).encode()),
        "corpus_sha256": digest(json.dumps(inherited, sort_keys=True).encode()),
        "assertions_sha256": digest(json.dumps(inherited["assertions"]).encode()),
        "static_test_definitions": len(inherited["cases"]),
        "static_assertions": len(inherited["assertions"]),
        "review_authority": REVIEW_AUTHORITY,
        "original_matrix_cases": len(original_cases),
        "original_executions": 2 * len(original_cases) + 3,
        "retained_original_executions": 2 * (len(original_cases) - len(REMOVED)) + 3,
        "retired_original_executions": 2 * len(REMOVED),
        "added_executions": 8,
        "documentation_catalog_names": sorted(documentation),
        "case_dispositions": dispositions,
        "non_matrix_parameter_dispositions": [
            {"test": "test_matrix_covers_real_served_catalog_and_computer_operations", "disposition": "retained"},
            *[{"test": "test_multi_call_order_and_duplicate_stream_events", "path": path,
               "disposition": "retained"} for path in ("chat", "agent")],
        ],
        "approved_matrix_delta": {
            "before_sha256": MATRIX_BEFORE_SHA256, "after_sha256": MATRIX_AFTER_SHA256,
            "retired_labels": ["builtin-" + name for name in sorted(REMOVED)],
            "added_labels": ["builtin-read_conversation", "builtin-analyze_audio",
                             "builtin-generate_audio", "builtin-audio_library"],
            "added_inputs": {"read_conversation": NEW_INPUT, "analyze_audio": audio_input,
                             **SOUND_INPUTS},
            "equality_assertion_changed": False,
            "contract": "unchanged equality assertion compares 66 fixture names to real Desktop documentation catalog",
        },
        "matrix_cases": len(cases),
        "matrix_executions": 2 * len(cases),
        "multi_call_executions": 2,
        "catalog_guard_executions": 1,
        "builtin_fixture_count": len(expected),
        "documentation_catalog_count": len(documentation),
        "missing_from_documentation": sorted(expected - documentation),
        "missing_from_frozen_inputs": sorted(documentation - expected),
        "missing_schema_case_labels": [case.label for case in cases
                                       if case.name in expected - documentation],
        "case_labels_sha256": digest(json.dumps([c.label for c in cases]).encode()),
        "corpus_equal": corpus(tree) == inherited,
        "complete_reverse_replay": verify(original, tree),
        "setup_hunks": [{
            "symbol": symbol, "line": rule[0], "column": rule[1],
            "operation": operation,
            "before_sha256": rule[2], "after_sha256": rule[3],
            "after_source": rule[4], "kind": kind,
        } for rule, (symbol, operation, kind) in zip(SETUP_HUNKS, HUNK_EVIDENCE, strict=True)],
    }
