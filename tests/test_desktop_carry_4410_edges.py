"""Desktop's own cases for code carried from Odin 4.37.0-4.41.0.

Odin's suites reach these through his web page or his user tiers, which Desktop does not have:
a paused session, a saved ``${VAR}``, the app list, a PDF page, a request that is not the owner's.
"""

from __future__ import annotations

import sys
from unittest.mock import patch

import pytest

from src.computer.error_guidance import failure_guidance
from src.config.persistence import preserve_submitted, submitted_leaves
from src.config.schema import Config, ToolsConfig
from src.desktop.management import MethodError
from src.tools.executor import ToolExecutor, _user_id_ctx
from tests.test_desktop_computer_binding import management_graph  # noqa: F401 - shared fixture
from tests.test_desktop_odin_4410_settings_saves import COMPAT, ORIGINAL, profile, text
from tests.test_desktop_settings import save
from tests.test_handlers_files_docs import _binary, _fake_fitz, _tools


def test_a_paused_session_is_resumed_and_the_action_is_not_replayed():
    result = failure_guidance({"status": "not_satisfied", "state": "paused", "released": True})
    assert result["next_action"] == "resume"
    assert result["instruction"].startswith("Resume with the current generation")
    assert "Do not replay the previous action." in result["instruction"]


def test_a_reference_sent_under_a_settings_old_name_is_kept_as_typed():
    sent = {"search": {"chromadb_path": "${ODIN_828_DATA:-/srv/odin}/search"}}
    config = Config.model_validate({"search": {"chromadb_path": "/srv/odin/search"}})
    leaves = submitted_leaves(sent, config.model_dump(), Config)
    assert leaves == [(("search", "search_db_path"), "/srv/odin/search", ("chromadb_path",))]
    path, value, aliases = preserve_submitted(leaves, sent)[0]
    assert value == "${ODIN_828_DATA:-/srv/odin}/search"
    assert (path, aliases) == (("search", "search_db_path"), ("chromadb_path",))


async def test_a_list_its_own_rules_shorten_cannot_keep_a_reference(tmp_path, monkeypatch):
    """Both entries name one provider, so there is no telling which spelling belongs in the file."""
    monkeypatch.setenv("ODIN_828_PROVIDER", "together")
    service = profile(tmp_path)
    before = service.config.model_copy(deep=True)
    with pytest.raises(MethodError, match="cannot be saved as written; check its entries") as error:
        await save(service, COMPAT, [{"path": "openai_compatible.openrouter.order",
                                      "value": ["together", "${ODIN_828_PROVIDER}"]}])
    assert error.value.code == "bad_request" and "together" not in str(error.value)
    assert text(service) == ORIGINAL and service.config == before


async def test_the_app_list_alone_changes_nothing_that_is_running(management_graph):  # noqa: F811
    """Odin reads the list when he starts; a session in use keeps the one it began with."""
    g = management_graph
    await g.service.start()
    apps = ["org.gnome.gedit.desktop"]
    desired = Config.model_validate({"computer": {"open_app_allowlist": apps}})
    change = [(("computer", "open_app_allowlist"), apps)]
    assert g.service.prepare_settings(desired, change) is None
    assert g.controller.enabled is True
    with pytest.raises(MethodError) as error:
        g.service.prepare_settings(desired, [*change, (("computer", "display"), ":99")])
    assert error.value.code == "capability_unavailable"
    g.backend.assert_not_called()


async def test_a_pdf_page_that_does_not_exist_is_the_whole_answer():
    with patch.dict(sys.modules, {"fitz": _fake_fitz(pages=["one", "two"])}), _binary():
        for pages, answer in (("3", "Page 3 does not exist; this PDF has 2 pages."),
                              ("last", "Cannot read the page range")):
            result = await _tools()._handle_analyze_pdf(
                {"host": "s", "path": "/p", "pages": pages})
            said, code = result
            assert said.startswith(answer) and code == 1


@pytest.mark.parametrize("owner, named", [(True, True), (False, False)])
def test_a_result_names_a_tool_only_to_the_owner(management_graph, tmp_path, owner, named):  # noqa: F811
    g = management_graph
    executor = ToolExecutor(ToolsConfig(), memory_path=str(tmp_path / "memory.json"),
                            permission_manager=g.permissions)
    token = _user_id_ctx.set(g.owner.owner_id if owner else "someone-else")
    try:
        assert executor._tool_usable("analyze_image") is named
    finally:
        _user_id_ctx.reset(token)
