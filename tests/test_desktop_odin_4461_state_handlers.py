"""#903: different Desktop owners have independent profiles, even with the same ID."""

from tests.test_handlers_state_lists import _make


async def test_personal_ownership_isolation(tmp_path):
    first, _ = _make(tmp_path / "profile-one")
    second, _ = _make(tmp_path / "profile-two")
    await first._handle_manage_list(
        {"action": "add", "list_name": "secret", "items": ["x"], "owner": "personal"},
        user_id="owner")
    shown = await second._handle_manage_list(
        {"action": "show", "list_name": "secret"}, user_id="owner")
    assert shown == "The 'secret' list is empty."
    assert "secret" not in await second._handle_manage_list({"action": "list_all"}, user_id="owner")
    assert "**secret** (1 items) [personal]" in await first._handle_manage_list(
        {"action": "list_all"}, user_id="owner")
