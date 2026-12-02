"""Complete frozen synthetic vision corpus, with no setup or behavior adaptation.

The other mapped controls suites are not partially exported here: their removed
transport or identity contracts require disposition, not a compatibility facade.
"""
from __future__ import annotations

import ast
import hashlib
from types import ModuleType

from scripts.maintenance.fixture_corpus import corpus, dump, frozen_source, register_module

CORPUS_SELECTIONS = {"test_computer_native_vision_r5": None}
CORPUS_EXCLUSIONS = {
    "test_computer_native_vision_r5": [
        {
            "case": "test_real_aiohttp_serialized_request_preserves_pixels_and_correlation",
            "reviewer": "Claude, Odin Desktop 1.10.0 carry of Odin 4.27.0 (PR #749)",
            "reason": (
                "Odin 4.27.1 keeps ten recent frames in view, so this case's two-frame trim no"
                " longer happens unforced; Odin's 4.30.0 version (it sets the limit to two) runs"
                " in tests/test_desktop_odin_4300_computer_native_vision_r5.py"),
            "source_path": "tests/test_computer_native_vision_r5.py",
            "source_sha256": "41fd36c3afe06c24f1221d9a809fba96efddd4f77d12878080f6a4984b6681c7"
        },
    ],
}
SUITES = {
    "test_computer_native_vision_r5": (
        "41fd36c3afe06c24f1221d9a809fba96efddd4f77d12878080f6a4984b6681c7"
    )
}
SOURCE_PATH = "tests/test_computer_native_vision_r5.py"
SOURCE_SHA256 = "41fd36c3afe06c24f1221d9a809fba96efddd4f77d12878080f6a4984b6681c7"


def validate_source(source):
    """Fail before compiling changed source, assertions or case signatures."""
    if hashlib.sha256(source).hexdigest() != SOURCE_SHA256:
        raise ValueError("controls vision baseline bytes changed")
    original = ast.parse(source, filename=SOURCE_PATH)
    adapted = ast.parse(source, filename=SOURCE_PATH)
    if corpus(original) != corpus(adapted) or dump(original) != dump(adapted):
        raise ValueError("controls vision complete AST changed")
    return original, adapted


def load(namespace):
    original, tree = validate_source(frozen_source(SOURCE_PATH))
    module = ModuleType("frozen_step8_controls_vision")
    module.__dict__["__file__"] = SOURCE_PATH
    exec(compile(tree, SOURCE_PATH, "exec"), module.__dict__)
    for name in CORPUS_SELECTIONS:
        register_module(namespace, module, prefix="controls_vision",
                        excluded=[item['case'] for item in CORPUS_EXCLUSIONS.get(name, ())])
    return original, tree
