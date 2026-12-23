"""Odin 4.37.0's learned entries that share a key (#808), through Desktop's ``learned.*``.

A lesson for everyone and the owner's own may have one key. An edit or a delete by that key
alone used to reach the first one, or both.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from src.desktop.learned_context import LearnedContextService
from src.desktop.management import MethodError

SHARED = {"key": "tone", "content": "Shared lesson", "category": "operational"}
OWN = {**SHARED, "content": "My lesson", "user_id": "owner"}


@pytest.fixture
def learned(tmp_path):
    path = tmp_path / "learned.json"
    path.write_text(json.dumps(
        {"version": 2, "last_reflection": None, "entries": [SHARED, OWN]}))
    service = LearnedContextService(SimpleNamespace(data_dir=tmp_path))
    return service, lambda: [
        entry["content"] for entry in json.loads(path.read_text())["entries"]]


@pytest.mark.parametrize("whose, left, edited", [
    (None, ["My lesson"], ["Edited", "My lesson"]),
    ("owner", ["Shared lesson"], ["Shared lesson", "Edited"]),
])
async def test_an_entry_is_changed_for_the_one_it_belongs_to(learned, whose, left, edited):
    service, contents = learned
    changed = await service.handle("learned.update", {
        "key": "tone", "content": "Edited", "user_id": whose})
    assert changed["content"] == "Edited" and changed.get("user_id") == whose
    assert contents() == edited
    assert await service.handle("learned.delete", {"key": "tone", "user_id": whose}) == {
        "status": "deleted", "key": "tone"}
    assert contents() == left
    # The key is unique again, so it is enough.
    await service.handle("learned.delete", {"key": "tone"})
    assert contents() == []


async def test_an_owner_an_older_file_has_as_a_number_is_still_an_owner(learned):
    """The page gets it as text: it would round one this long to the other's."""
    service, contents = learned
    service.reflector._path.write_text(json.dumps({"version": 2, "last_reflection": None,
        "entries": [SHARED, *({**OWN, "content": str(owner), "user_id": owner}
                              for owner in (123456789012345679, 123456789012345680))]}))
    shown = (await service.handle("learned.list", {}))["entries"]
    assert [entry.get("user_id") for entry in shown] == [
        None, "123456789012345679", "123456789012345680"]
    mine = {"key": "tone", "user_id": shown[1]["user_id"]}
    await service.handle("learned.update", {**mine, "content": "Mine"})
    assert contents() == ["Shared lesson", "Mine", "123456789012345680"]
    await service.handle("learned.delete", mine)
    assert contents() == ["Shared lesson", "123456789012345680"]


@pytest.mark.parametrize("params, code", [
    ({}, "conflict"), ({"user_id": 7}, "bad_request"), ({"user_id": "somebody"}, "not_found")])
async def test_an_entry_nobody_named_is_left_alone(learned, params, code):
    service, contents = learned
    for method, change in (("learned.update", {"content": "Edited"}), ("learned.delete", {})):
        with pytest.raises(MethodError) as error:
            await service.handle(method, {"key": "tone", **change, **params})
        assert error.value.code == code
    assert contents() == ["Shared lesson", "My lesson"]
