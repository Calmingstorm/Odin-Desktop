"""The Odin 4.36.1-4.41.0 carry's case authority (Desktop 1.13.0): exact rows only."""
from copy import deepcopy
from pathlib import Path

import pytest

from scripts.maintenance import phase2_suites as checker
from tests.desktop_adapters.step8_6a_tools import CORPUS_EXCLUSIONS as MCP_ROWS
from tests.desktop_adapters.step8_review_search_attachments import (
    CORPUS_EXCLUSIONS as ATTACHMENT_ROWS,
)

ROOT = Path(__file__).resolve().parents[1]
ATTACHMENTS = "tests/test_attachments.py"
MCP = "tests/test_mcp_client_eras.py"
CARRIED = {
    ATTACHMENTS: ATTACHMENT_ROWS["test_attachments"],
    MCP: MCP_ROWS["test_mcp_client_eras"],
}
AUTHORITY = (checker.ODIN_4410_REVIEWER, checker.ODIN_4410_CASE_SOURCE_SHA256,
             checker.ODIN_4410_CASE_REASONS)


def carried(path):
    return deepcopy(CARRIED[path])


@pytest.mark.parametrize("path", [ATTACHMENTS, MCP])
def test_the_adapter_rows_are_the_registered_ones(path):
    sha = checker.ODIN_4410_CASE_SOURCE_SHA256[path]
    assert carried(path) == [{
        "case": case, "reviewer": checker.ODIN_4410_REVIEWER, "reason": reason,
        "source_path": path, "source_sha256": sha,
    } for case, reason in sorted(checker.ODIN_4410_CASE_REASONS[path].items())]
    assert checker._case_retirements(ROOT, path, sha, carried(path))
    assert checker._carry_case_retirements(ROOT, path, sha, carried(path), *AUTHORITY)


def test_only_these_six_cases_retire():
    assert {path: len(rows) for path, rows in CARRIED.items()} == {ATTACHMENTS: 5, MCP: 1}
    assert set(checker.ODIN_4410_CASE_REASONS) == set(checker.ODIN_4410_CASE_SOURCE_SHA256) == {
        ATTACHMENTS, MCP}


@pytest.mark.parametrize("path", [ATTACHMENTS, MCP])
@pytest.mark.parametrize("field", ["case", "reviewer", "reason", "source_path", "source_sha256"])
def test_each_field_is_pinned(path, field):
    sha = checker.ODIN_4410_CASE_SOURCE_SHA256[path]
    rows = carried(path)
    rows[-1][field] = "unreviewed"
    assert not checker._case_retirements(ROOT, path, sha, rows)


@pytest.mark.parametrize("path", [ATTACHMENTS, MCP])
def test_a_case_is_never_retired_twice_or_by_an_unknown_name(path):
    sha = checker.ODIN_4410_CASE_SOURCE_SHA256[path]
    assert not checker._case_retirements(ROOT, path, sha, carried(path) * 2)
    unknown = carried(path)
    unknown[0]["case"] = "TestNoSuchClass.test_no_such_case"
    assert not checker._case_retirements(ROOT, path, sha, unknown)
    assert not checker._case_retirements(ROOT, path, "0" * 64, carried(path))
    assert not checker._case_retirements(ROOT, path, sha, "not a list")
    assert checker._case_retirements(ROOT, path, sha, [])


def test_an_earlier_reviewer_cannot_claim_a_case_of_this_carry():
    rows = carried(MCP)
    rows[0]["reviewer"] = checker.ODIN_4340_REVIEWER
    assert not checker._case_retirements(
        ROOT, MCP, checker.ODIN_4410_CASE_SOURCE_SHA256[MCP], rows)


def test_the_earlier_carry_keeps_its_own_authority():
    for path, reasons in checker.ODIN_4340_CASE_REASONS.items():
        sha = checker.ODIN_4340_CASE_SOURCE_SHA256[path]
        rows = [{"case": case, "reviewer": checker.ODIN_4340_REVIEWER, "reason": reason,
                 "source_path": path, "source_sha256": sha}
                for case, reason in sorted(reasons.items())]
        assert checker._case_retirements_before_4410(ROOT, path, sha, rows)
        rows[0]["reviewer"] = checker.ODIN_4410_REVIEWER
        assert not checker._case_retirements_before_4410(ROOT, path, sha, rows)
