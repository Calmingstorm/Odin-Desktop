"""#903: the authenticated profile, not a historical user label, owns private lists."""

from tests.test_handlers_state_lists import _make


async def test_guards_and_access(tmp_path):
    tools, _ = _make(tmp_path)
    call = tools._handle_manage_list
    assert "list_name is required" in await call({"action": "show", "list_name": ""})
    assert "Unknown action" in await call({"action": "frobnicate", "list_name": "x"})
    assert "No lists exist yet" in await call({"action": "list_all"})
    await call({"action": "add", "list_name": "secret", "items": ["private"],
                "owner": "personal"}, user_id="old-id")
    assert "is empty" in await call({"action": "show", "list_name": "secret",
                                     "owner": "shared_only"}, user_id="owner")
    assert "private" in await call({"action": "show", "list_name": "secret",
                                    "owner": "shared"}, user_id="owner")
