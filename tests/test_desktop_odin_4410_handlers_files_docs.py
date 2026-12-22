"""Odin 4.41.0's tests/test_handlers_files_docs.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

from __future__ import annotations

import pytest

from src.tools.handlers.files_docs import FilesDocsTools


class TestParsePageRange:
    @pytest.mark.parametrize("pages, expected", [
        ("3", [3]), ("2-4", [2, 3, 4]), (" 2 - 4 ", [2, 3, 4]), ("2\u20134", [2, 3, 4]),
        ("8-15", [8, 9, 10]),  # starts inside the document: stops at its last page
        ("0-2", [1, 2]),
        ("1,3,5", [1, 3, 5]), ("1-3, 7", [1, 2, 3, 7]), ("7,2,7,1-2", [7, 2, 1]),
        ("4-", [4, 5, 6, 7, 8, 9, 10]), ("10-", [10]),
        ("all", list(range(1, 11))), ("ALL", list(range(1, 11))), ("  ", list(range(1, 11))),
    ])
    def test_pages_asked_for(self, pages, expected):
        assert [i + 1 for i in FilesDocsTools._parse_page_range(pages, 10)] == expected

    @pytest.mark.parametrize("pages, error", [
        ("12", "Page 12 does not exist; this PDF has 10 pages."),
        ("0", "Page 0 does not exist; this PDF has 10 pages."),
        ("12-15", "Pages 12-15 do not exist; this PDF has 10 pages."),
        ("12-", "Page 12 does not exist; this PDF has 10 pages."),
        ("1,12,14-20", "Pages 12, 14-20 do not exist; this PDF has 10 pages."),
    ])
    def test_pages_the_document_does_not_have(self, pages, error):
        """#902: these returned the whole document or "no extractable text"."""
        with pytest.raises(ValueError) as caught:
            FilesDocsTools._parse_page_range(pages, 10)
        assert str(caught.value) == error

    @pytest.mark.parametrize("pages", [
        "5-3", "a-b", "notanint", "-5", "1,,3", "1,", "2-4-6", "3.5", "[1, 3]", "first", "9" * 5000,
    ])
    def test_unreadable_pages_get_the_accepted_forms(self, pages):
        with pytest.raises(ValueError, match=r"Cannot read the page range .*1,3,5-7"):
            FilesDocsTools._parse_page_range(pages, 10)
