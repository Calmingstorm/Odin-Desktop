"""The Odin 4.31.0-4.34.0 carry's case authority (Desktop 1.11.0): exact rows only."""
from copy import deepcopy
from pathlib import Path

import pytest

from scripts.maintenance import phase2_suites as checker

ROOT = Path(__file__).resolve().parents[1]
DISPATCH = "tests/characterization/test_executor_dispatch_parity.py"
CASE = "TestDispatchTable.test_table_keys_match_executor_routed"


def carried():
    from tests.desktop_adapters.step8_review_dispatch import CORPUS_EXCLUSIONS
    rows = CORPUS_EXCLUSIONS["characterization/test_executor_dispatch_parity"]
    return deepcopy([row for row in rows if row["reviewer"] == checker.ODIN_4340_REVIEWER])


def test_the_adapter_row_is_the_registered_one():
    assert carried() == [{
        "case": CASE,
        "reviewer": checker.ODIN_4340_REVIEWER,
        "reason": checker.ODIN_4340_CASE_REASONS[DISPATCH][CASE],
        "source_path": DISPATCH,
        "source_sha256": checker.ODIN_4340_CASE_SOURCE_SHA256[DISPATCH],
    }]
    sha = checker.ODIN_4340_CASE_SOURCE_SHA256[DISPATCH]
    assert checker._carry_case_retirements(
        ROOT, DISPATCH, sha, carried(), checker.ODIN_4340_REVIEWER,
        checker.ODIN_4340_CASE_SOURCE_SHA256, checker.ODIN_4340_CASE_REASONS)


@pytest.mark.parametrize("field", ["case", "reviewer", "reason", "source_path", "source_sha256"])
def test_each_field_is_pinned(field):
    sha = checker.PR35_CASE_SOURCE_SHA256[DISPATCH]
    from tests.desktop_adapters.step8_review_dispatch import CORPUS_EXCLUSIONS
    rows = deepcopy(CORPUS_EXCLUSIONS["characterization/test_executor_dispatch_parity"])
    assert checker._case_retirements(ROOT, DISPATCH, sha, rows)
    rows[-1][field] = "unreviewed"
    assert not checker._case_retirements(ROOT, DISPATCH, sha, rows)


def test_a_case_is_never_retired_twice_or_by_an_unknown_name():
    sha = checker.ODIN_4340_CASE_SOURCE_SHA256[DISPATCH]
    authority = (checker.ODIN_4340_REVIEWER, checker.ODIN_4340_CASE_SOURCE_SHA256,
                 checker.ODIN_4340_CASE_REASONS)
    assert not checker._carry_case_retirements(ROOT, DISPATCH, sha, carried() * 2, *authority)
    unknown = carried()
    unknown[0]["case"] = "TestDispatchTable.test_no_such_case"
    assert not checker._carry_case_retirements(ROOT, DISPATCH, sha, unknown, *authority)
    assert not checker._carry_case_retirements(ROOT, DISPATCH, "0" * 64, carried(), *authority)
    assert not checker._carry_case_retirements(ROOT, DISPATCH, sha, [["not", "a row"]],
                                               *authority)
    assert not checker._carry_case_retirements(ROOT, DISPATCH, sha, "not a list", *authority)
    assert checker._carry_case_retirements(ROOT, DISPATCH, sha, [], *authority)


def test_the_earlier_carry_keeps_its_own_authority():
    for path, reasons in checker.ODIN_4300_CASE_REASONS.items():
        sha = checker.ODIN_4300_CASE_SOURCE_SHA256[path]
        rows = [{"case": case, "reviewer": checker.ODIN_4300_REVIEWER, "reason": reason,
                 "source_path": path, "source_sha256": sha}
                for case, reason in sorted(reasons.items())]
        assert checker._odin_4300_case_retirements(ROOT, path, sha, rows)
        rows[0]["reviewer"] = checker.ODIN_4340_REVIEWER
        assert not checker._odin_4300_case_retirements(ROOT, path, sha, rows)
