"""State commands exercise the same primitives and locks as actual tools."""
import asyncio
import json

import pytest

from src.desktop.management import MethodError
from src.desktop.paths import ProfilePaths
from src.desktop.state import METHODS, READ_METHODS, StateService
from src.tools.executor import ToolExecutor


@pytest.fixture
def state(tmp_path):
    paths = ProfilePaths.from_xdg("state", home=tmp_path, environ={})
    executor = ToolExecutor(memory_path=str(paths.data_dir / "memory.json"), profile_paths=paths)
    return StateService(paths, "owner", memory=executor, lists=executor), executor


@pytest.mark.asyncio
async def test_tool_and_management_share_memory_and_prompt(state):
    service, executor = state
    assert service.memory is executor
    assert service.lists is executor.state_tools
    await executor.state_tools._handle_memory_manage(
        {"action": "save", "key": "tool", "value": "tool value"}, user_id="owner")
    assert await service.handle("memory.get", {"scope": "user_owner", "key": "tool"}) == {
        "scope": "user_owner", "key": "tool", "value": "tool value"}
    assert await service.handle("memory.set", {"scope": "global", "key": "count", "value": 42}) == {
        "status": "saved", "scope": "global", "key": "count"}
    assert executor._load_memory_for_user("owner") == {"tool": "tool value", "count": "42"}
    assert await service.handle("memory.list", {}) == {
        "global": {"keys": ["count"], "count": 1},
        "user_owner": {"keys": ["tool"], "count": 1}}
    assert await service.handle("memory.get", {"scope": "global"}) == {
        "scope": "global", "entries": {"count": "42"}}
    reopened = StateService(service.paths, "owner")
    assert (await reopened.handle("memory.get", {"scope": "global"}))["entries"] == {"count": "42"}


@pytest.mark.asyncio
async def test_fresh_memory_lists_only_retained_scopes_without_creation(state, monkeypatch):
    service, executor = state
    path = service.paths.data_dir / "memory.json"
    assert not path.exists()

    def unexpected_save(data):
        pytest.fail("Reading absent scopes must not persist memory")

    monkeypatch.setattr(executor, "_save_all_memory", unexpected_save)
    # Executor's retained-store reader supplies the pinned empty global default.
    assert await service.handle("memory.list", {"owner_id": "other"}) == {
        "global": {"keys": [], "count": 0}}
    assert await service.handle("memory.get", {"scope": "global"}) == {
        "scope": "global", "entries": {}}
    for scope in ("user_owner", "user_other"):
        with pytest.raises(MethodError) as error:
            await service.handle("memory.get", {"scope": scope})
        assert error.value.code == "not_found"
        assert error.value.message == "scope not found"
    assert not path.exists()


@pytest.mark.asyncio
async def test_absent_personal_scope_reads_leave_existing_memory_unchanged(state):
    service, executor = state
    executor._save_all_memory({"global": {"existing": "value"}})
    path = service.paths.data_dir / "memory.json"
    before = path.read_bytes()
    assert await service.handle("memory.list", {}) == {
        "global": {"keys": ["existing"], "count": 1},
    }
    with pytest.raises(MethodError) as error:
        await service.handle("memory.get", {"scope": "user_owner"})
    assert error.value.code == "not_found"
    assert error.value.message == "scope not found"
    assert path.read_bytes() == before


@pytest.mark.asyncio
async def test_profile_writes_leave_alongside_state_untouched(tmp_path):
    sentinel = tmp_path / "alongside-memory.json"
    sentinel.write_text('{"global":{"other":"untouched"}}')
    paths = ProfilePaths.from_xdg("new", home=tmp_path, environ={})
    service = StateService(paths, "owner")
    await service.handle("memory.set", {"scope": "global", "key": "new", "value": "fresh"})
    assert sentinel.read_text() == '{"global":{"other":"untouched"}}'
    assert service.memory._load_all_memory() == {"global": {"new": "fresh"}}


@pytest.mark.asyncio
async def test_profile_owner_can_manage_all_retained_scopes_not_payload_tiers(state):
    service, executor = state
    executor._save_all_memory({"global": {}, "user_owner": {},
                               "user_other": {"hidden": "private"}})
    assert (await service.handle("memory.list", {"owner_id": "other"}))["user_other"] == {
        "keys": ["hidden"], "count": 1}
    assert await service.handle("memory.get", {"scope": "user_other", "key": "hidden"}) == {
        "scope": "user_other", "key": "hidden", "value": "private"}
    assert await service.handle("memory.set", {
        "scope": "user_other", "key": "hidden", "value": "x"}) == {
        "status": "saved", "scope": "user_other", "key": "hidden"}
    assert await service.handle("memory.delete", {"scope": "user_other", "key": "hidden"}) == {
        "status": "deleted", "scope": "user_other", "key": "hidden"}
    assert executor._load_all_memory()["user_other"] == {}


@pytest.mark.asyncio
async def test_bulk_validation_atomic_and_duplicate_count(state):
    service, executor = state
    await service.handle("memory.set", {"scope": "global", "key": "one", "value": ""})
    for bad in ({"scope": "", "key": "hidden"}, None, {"scope": "global", "key": 3}):
        with pytest.raises(MethodError) as error:
            await service.handle("memory.bulk_delete", {
                "entries": [{"scope": "global", "key": "one"}, bad]})
        assert error.value.message == "each entry must contain a scope and key"
        assert executor._load_all_memory()["global"] == {"one": ""}
    assert await service.handle("memory.bulk_delete", {"entries": [
        {"scope": "global", "key": "one"}, {"scope": "global", "key": "one"},
        {"scope": "global", "key": "absent"},
        {"scope": "user_other", "key": "missing"}]}) == {"status": "deleted", "count": 1}


@pytest.mark.asyncio
async def test_list_tool_write_management_read_delete(state):
    service, executor = state
    await executor.state_tools._handle_manage_list({
        "action": "add", "list_name": "Shopping", "items": ["paper"], "owner": "personal"},
        user_id="owner")
    result = await service.handle("lists.get", {"name": " Shopping "})
    assert result["name"] == "shopping"
    assert result["items"][0]["name"] == "paper"
    listed = await service.handle("lists.list", {})
    assert listed == {"items": [{"name": "shopping", "list_name": "shopping",
                                 "scope": "personal", "count": 1,
                                 "updated_at": result["items"][0]["added_at"]}]}
    assert await service.handle("lists.delete", {"name": "shopping"}) == {
        "status": "deleted", "name": "shopping"}
    assert executor.state_tools._load_lists_for_write() == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("first_scope", ["shared", "personal"])
async def test_same_name_lists_keep_old_profile_keys_and_exact_delete(state, first_scope):
    service, executor = state
    tools = executor.state_tools
    original = {
        "todo": {"owner": "old-id" if first_scope == "personal" else "shared",
                 "items": [{"name": "before", "done": True}]},
        "todo (2)": {"items": [{"name": "literal suffix"}]},
    }
    tools._save_lists(original)
    other = "shared" if first_scope == "personal" else "personal"
    await tools._handle_manage_list({
        "action": "add", "list_name": "Todo", "items": ["after"],
        "owner": "shared_only" if other == "shared" else "personal"}, user_id="owner")
    reopened = StateService(service.paths, "owner")
    rows = (await reopened.handle("lists.list", {}))["items"]
    keys = {(row["list_name"], row["scope"]): row["name"] for row in rows}
    assert keys == {("todo", first_scope): "todo", ("todo", other): "todo (3)",
                    ("todo (2)", "shared"): "todo (2)"}
    for (name, scope), key in keys.items():
        items = (await reopened.handle("lists.get", {"name": key}))["items"]
        shown = await tools._handle_manage_list({
            "action": "show", "list_name": name,
            "owner": "shared_only" if scope == "shared" else scope})
        assert items[0]["name"] in shown
    await reopened.handle("lists.delete", {"name": keys["todo", other]})
    with pytest.raises(MethodError, match="list not found"):
        await reopened.handle("lists.delete", {"name": keys["todo", other]})
    assert tools._load_lists_for_write() == original


@pytest.mark.asyncio
async def test_recycled_alias_cannot_open_or_delete_an_unrelated_list(state):
    service, executor = state
    call = executor.state_tools._handle_manage_list
    await call({"action": "add", "list_name": "todo", "items": ["ours"]})
    await call({"action": "add", "list_name": "todo", "owner": "personal", "items": ["mine"]})
    old = {"name": "todo (2)", "list_name": "todo", "scope": "personal"}
    assert (await service.handle("lists.get", old))["items"][0]["name"] == "mine"
    await call({"action": "delete", "list_name": "todo", "owner": "personal"})
    await call({"action": "add", "list_name": "todo (2)", "items": ["unrelated"]})
    for method in ("lists.get", "lists.delete"):
        for stale in (old, {**old, "scope": "shared"}, {**old, "list_name": "todo (2)"}):
            with pytest.raises(MethodError) as error:
                await service.handle(method, stale)
            assert error.value.code == "conflict"
    legacy = await service.handle("lists.get", {"name": "todo (2)"})
    assert legacy["items"][0]["name"] == "unrelated"
    await service.handle("lists.delete", {
        "name": "todo (2)", "list_name": "todo (2)", "scope": "shared"})
    assert "ours" in await call({"action": "show", "list_name": "todo"})


@pytest.mark.asyncio
async def test_concurrent_memory_writes_keep_all_values(state):
    service, executor = state
    async def tool_write(index):
        return await executor.state_tools._handle_memory_manage(
            {"action": "save", "scope": "global", "key": f"t{index}", "value": "value"},
            user_id="owner")
    await asyncio.gather(*(service.handle("memory.set", {
        "scope": "global", "key": f"m{i}", "value": "value"}) for i in range(20)),
        *(tool_write(i) for i in range(20)))
    assert len(executor._load_all_memory()["global"]) == 40


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["memory", "lists"])
async def test_corrupt_store_never_overwritten(state, kind):
    service, _ = state
    path = service.paths.data_dir / f"{kind}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not valid json")
    for method, params in ((f"{kind}.list", {}),
                           ("memory.set", {"scope": "global", "key": "x", "value": "y"})
                           if kind == "memory" else ("lists.delete", {"name": "x"})):
        with pytest.raises(MethodError):
            await service.handle(method, params)
        assert path.read_text() == "not valid json"


@pytest.mark.asyncio
async def test_scrubs_read_values_and_storage_failure(state, monkeypatch):
    service, executor = state
    secret = "password=example-sensitive-value"
    await service.handle("memory.set", {"scope": "global", "key": "note", "value": secret})
    assert secret not in json.dumps(await service.handle("memory.get", {"scope": "global"}))
    def fail(data):
        raise OSError(secret)
    monkeypatch.setattr(executor, "_save_all_memory", fail)
    with pytest.raises(MethodError) as error:
        await service.handle("memory.set", {"scope": "global", "key": "new", "value": "x"})
    assert secret not in str(error.value)
    assert error.value.disposition == "outcome_unknown"


@pytest.mark.asyncio
@pytest.mark.parametrize("method,params", [
    ("memory.set", {"scope": "global", "key": "x"}),
    ("memory.get", {"scope": "global", "key": "absent"}),
    ("memory.delete", {"scope": "global", "key": "absent"}),
    ("lists.get", {"name": "absent"}), ("lists.delete", {"name": "absent"}),
    ("memory.bulk_delete", {"entries": []}), ("memory.get", {}),
    ("invalid", {}), ("memory.list", []),
])
async def test_invalid_and_missing_are_errors(state, method, params):
    with pytest.raises(MethodError):
        await state[0].handle(method, params)


def test_method_classification_and_lazy_profile(tmp_path):
    paths = ProfilePaths.from_xdg(home=tmp_path, environ={})
    service = StateService(paths, "owner")
    assert service._memory is None and service._lists is None
    assert not paths.data_dir.exists()
    assert READ_METHODS < METHODS
