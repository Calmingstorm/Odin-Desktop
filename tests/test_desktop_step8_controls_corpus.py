"""Whole synthetic corpus plus fail-closed loader proofs; never a live desktop."""
import ast

import pytest

from scripts.maintenance.fixture_corpus import corpus, dump, frozen_source
from tests.desktop_adapters import step8_controls
from tests.desktop_adapters.step8_controls import load

ORIGINAL, ADAPTED = load(globals())
RETIRED = "test_real_aiohttp_serialized_request_preserves_pixels_and_correlation"


def test_controls_loader_rejects_changed_source_before_compile():
    with pytest.raises(ValueError, match="baseline bytes"):
        step8_controls.validate_source(frozen_source(step8_controls.SOURCE_PATH) + b"\n")


def test_controls_loader_has_exact_complete_ast_and_one_reviewed_exclusion():
    from scripts.maintenance import phase2_suites as checker

    assert dump(ORIGINAL) == dump(ADAPTED)
    assert corpus(ORIGINAL) == corpus(ADAPTED)
    assert step8_controls.CORPUS_SELECTIONS == {"test_computer_native_vision_r5": None}
    # Odin 4.27.1 (Desktop 1.10.0) superseded exactly one case; its 4.30.0 version runs in
    # tests/test_desktop_odin_4300_computer_native_vision_r5.py.
    rows = step8_controls.CORPUS_EXCLUSIONS["test_computer_native_vision_r5"]
    assert set(step8_controls.CORPUS_EXCLUSIONS) == {"test_computer_native_vision_r5"}
    assert [row["case"] for row in rows] == [RETIRED]
    assert checker._case_retirements(checker.ROOT, step8_controls.SOURCE_PATH,
                                     step8_controls.SOURCE_SHA256, rows)
    widened = [dict(rows[0], case="test_resume_defaults_closed_frame_state")]
    assert not checker._case_retirements(checker.ROOT, step8_controls.SOURCE_PATH,
                                         step8_controls.SOURCE_SHA256, widened)
    inherited = {node.name for node in ORIGINAL.body
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and node.name.startswith("test_")}
    exported = {name.removeprefix("test_controls_vision_") for name in globals()
                if name.startswith("test_controls_vision_")}
    assert RETIRED in inherited
    assert exported == {name.removeprefix("test_") for name in inherited - {RETIRED}}


def test_controls_loader_rejects_archive_reader_failure(monkeypatch):
    def denied(_path):
        raise ValueError("retained frozen evidence unavailable")

    monkeypatch.setattr(step8_controls, "frozen_source", denied)
    with pytest.raises(ValueError, match="retained frozen evidence unavailable"):
        step8_controls.load({"__name__": "unreachable_controls_module"})
