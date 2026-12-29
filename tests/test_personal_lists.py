"""#903: one owner per Desktop profile, independent personal and shared names."""

import asyncio
import json

import pytest

from src.tools.execution_outcome import ToolFailure
from src.tools.executor import ToolExecutor
from tests.desktop_adapters.carry_4410 import ready
from tests.test_handlers_state_lists import _make


def request(action, owner=None, item="item", name=" Todo "):
    args = {"action": action, "list_name": name, "items": [item]}
    if owner is not None:
        args["owner"] = owner
    return args


async def test_personal_and_shared_through_executor(tmp_path):
    ex = ready(ToolExecutor(memory_path=str(tmp_path / "memory.json")), "manage_list")

    async def call(*args):
        result = await ex.execute("manage_list", request(*args), user_id="owner")
        assert result.ok, result.output
        return result.output

    await call("add", "personal", "buy milk")
    assert "[shared]" in await call("add", "shared_only", "post rota")
    assert await call("list_all") == (
        "**Your Lists**\n\n- **todo** (1 items) [personal]\n- **todo** (1 items) [shared]"
    )
    result = await call("show")
    assert "[personal]" in result and "buy milk" in result and "post rota" not in result
    assert "[personal]" in await call("add", "shared", "secret")
    assert "post rota" in await call("show", "shared_only")
    assert "secret" not in await call("show", "shared_only")


@pytest.mark.parametrize("owner", [None, "personal", "shared", "shared_only"])
async def test_all_actions_select_the_same_scope_and_say_which(tmp_path, owner):
    st, _ = _make(tmp_path)
    call = st._handle_manage_list
    await call(request("add", "shared", "public"), user_id="me")
    result = await call(request("add", "personal", "private"), user_id="me")
    assert "[personal]" in result and "public" not in result
    shared = owner == "shared_only"
    other = "personal" if shared else "shared_only"
    untouched = await call(request("show", other), user_id="me")
    for action, fragment in [
        ("show", "public" if shared else "private"), ("add", "Added"),
        ("mark_done", "Marked done"), ("mark_undone", "Marked undone"),
        ("remove", "Removed"), ("clear", "Cleared 1"), ("clear", "already empty"),
        ("show", "is empty"), ("delete", "Deleted"),
    ]:
        result = await call(request(action, owner), user_id="me")
        assert fragment in result and not isinstance(result, ToolFailure)
        assert ("[shared]" if shared else "[personal]") in result
        if action != "delete":
            assert await call(request("show", other), user_id="me") == untouched
    remaining = await call(request("show"), user_id="me")
    assert ("private" if shared else "public") in remaining


@pytest.mark.parametrize("owner", [None, "personal", "shared", "shared_only"])
async def test_other_profile_and_absent_indistinguishable_even_after_writes(tmp_path, owner):
    async def observe(path, hidden):
        st, _ = _make(path / "current")
        other, _ = _make(path / "other")
        if hidden:
            await other._handle_manage_list(request("add", "personal", "secret"), user_id="owner")
        results = []
        for action in ("list_all", "show", "remove", "clear", "mark_done", "mark_undone",
                       "delete", "unknown", "add", "list_all", "show", "delete", "list_all"):
            result = await st._handle_manage_list(request(action, owner), user_id="owner")
            results.append((type(result), str(result)))
        if hidden:
            assert "secret" in await other._handle_manage_list(request("show"), user_id="owner")
        return results

    assert await observe(tmp_path / "hidden", True) == await observe(tmp_path / "empty", False)


@pytest.mark.parametrize("user", [None, "", "shared"])
async def test_personal_never_publishes_without_a_user_label(tmp_path, user):
    st, _ = _make(tmp_path)
    call = st._handle_manage_list
    for existing in (False, True):
        if existing:
            await call(request("add", item="public"))
        before = st._load_lists()
        result = await call(request("add", "personal", "secret"), user_id=user)
        assert not isinstance(result, ToolFailure)
        assert "secret" in await call(request("show", "personal"), user_id=user)
        assert "secret" not in await call(request("show", "shared_only"), user_id=user)
        for action in ("show", "remove", "clear", "mark_done", "mark_undone", "delete"):
            assert "public" not in await call(request(action, "personal", "public"), user_id=user)
        assert st._load_lists() == before


async def test_legacy_store_and_aliases_are_ordinary_lists_on_rollback(tmp_path):
    path = tmp_path / "lists.json"
    original = {
        "todo": {"owner": "alice", "items": [{"name": "original", "done": True}]},
        "todo (2)": {"owner": "shared", "items": [{"name": "keep"}]},
        "old": {"items": [{"name": "legacy"}]},
    }
    path.write_text(json.dumps(original))
    st, _ = _make(tmp_path)
    assert "original" in await st._handle_manage_list(request("show"), user_id="alice")
    assert "legacy" in await st._handle_manage_list(request("show", name="old"), user_id="bob")
    assert path.read_text() == json.dumps(original)
    await st._handle_manage_list(request("add", "shared_only", "ours"), user_id="bob")
    flat = json.loads(path.read_text())
    assert len(flat) == len(original) + 1
    assert all(flat[key] == value for key, value in original.items())
    alias = next(key for key in flat if key not in original)
    assert alias == "todo (3)"
    # A 1.13.1 edit keeps extra fields; the storage spelling is not a lookup bypass.
    flat[alias]["items"].append({"name": "rollback edit"})
    path.write_text(json.dumps(flat))
    call = _make(tmp_path)[0]._handle_manage_list
    assert "rollback edit" in await call(request("show", "shared_only"), user_id="bob")
    assert "ours" not in await call(request("show", name=alias), user_id="bob")
    await call(request("add", name=alias, item="real name"), user_id="eve")
    assert "real name" in await call(request("show", name=alias), user_id="eve")
    assert "original" in await call(request("show"), user_id="bob")
    assert "ours" in await call(request("show", "shared_only"), user_id="eve")


async def test_colliding_adds_are_serialized(tmp_path):
    st, _ = _make(tmp_path)
    scopes = ("personal", "shared_only")
    await asyncio.gather(*(
        st._handle_manage_list(request("add", scopes[i % 2], f"task-{i}"), user_id="owner")
        for i in range(30)
    ))
    for i, scope in enumerate(scopes):
        output = await st._handle_manage_list(request("show", scope), user_id="owner")
        assert output.count("task-") == 15
        assert all(f"task-{n} " in output for n in range(i, 30, 2))


async def test_name_recreated_during_downgrade_does_not_hide_an_edit(tmp_path):
    st, _ = _make(tmp_path)
    call = st._handle_manage_list
    await call(request("add", "personal", "private"), user_id="alice")
    await call(request("add", "shared_only", "household"), user_id="alice")
    await call(request("delete"), user_id="alice")
    # 4.42 knows the shared list by its alias. Add another 'todo' under the now-free key.
    flat = st._load_lists()
    flat["todo"] = {"owner": "shared", "items": [{"name": "second"}]}
    st._save_lists(flat)
    assert "household" in await call(request("show"))
    assert "second" in await call(request("show", name="todo (2)"))
    assert "Deleted" in await call(request("delete", name="todo (2)"))
    assert "household" in await call(request("show"))
