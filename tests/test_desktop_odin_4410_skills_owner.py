"""Odin 4.37.0-4.41.0's skill changes (#863, #876, #880) through Desktop's skills owner.

Odin's suite (tests/test_web_skills_v413.py) drives his web API. The app calls ``skills.*``
instead, while chat changes the same skills through its own tools.
"""

from __future__ import annotations

import asyncio
import threading
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.desktop.management import MethodError
from src.discord.native_tools.skills_tools import SkillTools
from src.permissions.manager import PermissionManager
from src.tools.execution_outcome import ToolFailure, is_tool_failure
from src.tools.skill_manager import SkillManager
from tests.test_desktop_skills import code, owner
from tests.test_desktop_skills import graph as graph


def packaged(name="demo", **kwargs):
    return code(name, dependencies=["anything"], **kwargs)


@contextmanager
def signed_in(graph):
    token = owner(graph)
    try:
        yield graph.service
    finally:
        PermissionManager.reset_request_owner(token)


def in_chat(manager, posted=None):
    async def post_file(_message, data, filename, _caption, **_kwargs):
        posted.append((data, filename))

    tools = SkillTools(skill_manager=manager, tool_catalog=MagicMock(),
                       prompt_builder=MagicMock(), assert_request=lambda _message: None,
                       post_file=post_file)

    async def run(tool, **values):
        result, _ = await tools.dispatch(
            tool, values, message=SimpleNamespace(), user_id="fixture",
            skill_file_delivery="send", effects=SimpleNamespace())
        return result

    return run


@pytest.fixture
def install(monkeypatch):
    """Package installs that last until the test ends them."""
    started, release = threading.Event(), threading.Event()

    def slow(*_args):
        started.set()
        assert release.wait(10)
        return [], [], []

    monkeypatch.setattr("src.tools.skill_manager.resolve_dependencies", slow)

    async def running():
        assert await asyncio.to_thread(started.wait, 5)

    yield SimpleNamespace(running=running, started=started, release=release)
    release.set()


async def refused(call, code_, text=""):
    with pytest.raises(MethodError) as error:
        await call
    assert error.value.code == code_ and text in str(error.value)


@pytest.mark.parametrize("name, source, reason", [
    ("run_command", code("run_command"), "conflicts"),
    ("new", code("other"), "doesn't match"),
    ("demo", code("other"), "doesn't match"),
    ("new", "bad syntax", "failed to load"),
    ("demo", "bad syntax", "failed to load"),
    ("new", code("new") + "# \ud83d", "failed to load"),
    ("demo", code() + "# \ud83d", "failed to load"),
])
async def test_a_refused_save_gives_its_reason_and_keeps_the_source(graph, name, source, reason):
    await graph.service.start()
    manager = graph.service.skill_manager
    with signed_in(graph) as skills:
        await skills.handle("skills.save", {"name": "demo", "code": code()})
        await refused(skills.handle("skills.save", {"name": name, "code": source}),
                      "bad_request", reason)
        assert set(manager._skills) == {"demo"}
        assert manager._skills["demo"].file_path.read_text() == code()


@pytest.mark.parametrize("name", ["error_report", "failed_jobs"])
async def test_success_is_not_decided_by_a_skills_name(graph, name):
    await graph.service.start()
    with signed_in(graph) as skills:
        for body in ("return 'ok'", "return 'updated'"):
            saved = await skills.handle(
                "skills.save", {"name": name, "code": code(name, body=body)})
            assert "successfully" in saved["result"]
        assert (await skills.handle("skills.get", {"name": name}))["code"] == code(
            name, body="return 'updated'")


@pytest.mark.parametrize("loaded", [True, False])
async def test_deleting_an_error_report_succeeds_once(graph, loaded):
    folder = graph.settings.paths.data_dir / "skills"
    folder.mkdir()
    path = folder / "error_report.py"
    path.write_text(code("error_report") if loaded else "invalid Python syntax here")
    await graph.service.start()
    assert graph.service.skill_manager.has_skill("error_report") is loaded
    with signed_in(graph) as skills:
        assert await skills.handle("skills.delete", {"name": "error_report"}) == {
            "result": "Skill 'error_report' deleted."}
        assert not path.exists() and await skills.handle("skills.list", {}) == []
        await refused(skills.handle("skills.delete", {"name": "error_report"}), "not_found")


@pytest.mark.parametrize("method, params, handler", [
    ("skills.delete", {}, "delete_skill"),
    ("skills.set_enabled", {"enabled": True}, "enable_skill"),
    ("skills.set_enabled", {"enabled": False}, "disable_skill"),
])
async def test_a_change_is_judged_by_its_marker_not_its_words(
    graph, monkeypatch, method, params, handler
):
    await graph.service.start()
    with signed_in(graph) as skills:
        await skills.handle("skills.save", {"name": "demo", "code": code()})
        words = "Success. Optional settings not found."
        monkeypatch.setattr(skills.skill_manager, handler, lambda _name: words)
        assert await skills.handle(method, {"name": "demo", **params}) == {"result": words}
        monkeypatch.setattr(skills.skill_manager, handler, lambda _name: ToolFailure("Gone."))
        await refused(skills.handle(method, {"name": "demo", **params}), "not_found")


@pytest.mark.parametrize("result, failed", [
    ("Skill 'backup' completed", False),  # a healthy skill's own words
    ("Error: disk full", True),  # settles as a failure in a real call too
])
async def test_the_test_button_settles_like_a_real_call(graph, result, failed):
    await graph.service.start()
    with signed_in(graph) as skills:
        await skills.handle(
            "skills.save", {"name": "demo", "code": code(body=f"return {result!r}")})
        assert await skills.handle("skills.test", {"name": "demo"}) == {
            "result": result, "is_error": failed}


async def test_the_test_button_reports_a_denial_as_an_error(graph, monkeypatch):
    await graph.service.start()
    with signed_in(graph) as skills:
        await skills.handle("skills.save", {"name": "demo", "code": code()})
        monkeypatch.setattr("src.tools.output_authorization.tool_scope_allows", lambda _name: False)
        tested = await skills.handle("skills.test", {"name": "demo"})
    assert tested["is_error"] is True and tested["result"].startswith("Permission denied")


@pytest.mark.parametrize("name", ["new", "demo"])
async def test_a_slow_save_does_not_hold_up_reading_the_skills(graph, install, name):
    await graph.service.start()
    manager = graph.service.skill_manager
    with signed_in(graph) as skills:
        await skills.handle("skills.save", {"name": "demo", "code": code()})
        saving = asyncio.create_task(skills.handle(
            "skills.save", {"name": name, "code": packaged(name)}))
        await install.running()
        listed = await asyncio.wait_for(skills.handle("skills.list", {}), 2)
        assert [row["name"] for row in listed] == ["demo"]
        shown = await asyncio.wait_for(skills.handle("skills.get", {"name": "demo"}), 2)
        assert shown["code"] == code()
        # As with chat, there is nothing to delete yet on create; an edit
        # reserves the existing name. Never queue a delete behind a slow save.
        await refused(asyncio.wait_for(skills.handle("skills.delete", {"name": name}), 2),
                      "busy" if name == "demo" else "not_found")
        install.release.set()
        assert "successfully" in (await saving)["result"]
        assert manager.has_skill(name)
        deleted = await skills.handle("skills.delete", {"name": name})
        assert deleted["result"] == f"Skill '{name}' deleted."
    assert name not in manager._skills and not (manager.skills_dir / f"{name}.py").exists()


async def test_a_change_never_crosses_a_save_that_is_still_loading(graph, install):
    await graph.service.start()
    manager = graph.service.skill_manager
    chat = in_chat(manager)
    with signed_in(graph) as skills:
        for name in ("demo", "other"):
            await skills.handle("skills.save", {"name": name, "code": code(name)})

        # Saved in the app, changed in chat.
        saving = asyncio.create_task(skills.handle(
            "skills.save", {"name": "demo", "code": packaged(body="return 'new'")}))
        await install.running()
        for tool, values in (("delete_skill", {}), ("edit_skill", {"code": code()})):
            answer = await chat(tool, name="demo", **values)
            assert is_tool_failure(answer) and "still being saved" in answer
        assert await chat("delete_skill", name="other") == "Skill 'other' deleted."
        # Turning it off counts at once, and stays when the new code arrives.
        assert "disabled" in await chat("disable_skill", name="demo")
        install.release.set()
        assert "successfully" in (await saving)["result"]
        assert not manager.is_enabled("demo")
        await skills.handle("skills.set_enabled", {"name": "demo", "enabled": True})
        assert await manager.execute("demo", {}, requester_id=skills.owner_id) == "new"

        # Saved in chat, changed in the app.
        install.started.clear()
        install.release.clear()
        saving = asyncio.create_task(chat(
            "edit_skill", name="demo", code=packaged(body="return 'chat'")))
        await install.running()
        for method, params in (("skills.delete", {}), ("skills.save", {"code": code()}),
                               ("skills.config.set", {"config": {}})):
            await refused(skills.handle(method, {"name": "demo", **params}),
                          "busy", "still being saved")
        install.release.set()
        assert "successfully" in await saving
        assert await manager.execute("demo", {}, requester_id=skills.owner_id) == "chat"
        assert await chat("delete_skill", name="demo") == "Skill 'demo' deleted."
    assert not (manager.skills_dir / "demo.py").exists() and not manager.has_skill("demo")


@pytest.mark.parametrize("save", ["app", "chat", "chat-create"])
async def test_a_setting_is_checked_against_the_code_that_will_use_it(graph, install, save):
    def source(kind, body="return str(1 + context.get_config('limit', 0))"):
        return packaged(config={"properties": {"limit": {"type": kind}}}, body=body)

    await graph.service.start()
    manager = graph.service.skill_manager
    chat = in_chat(manager)
    with signed_in(graph) as skills:
        if save != "chat-create":
            install.release.set()
            await skills.handle("skills.save", {
                "name": "demo", "code": source("string", "return 'old'")})
            install.started.clear()
            install.release.clear()
        if save == "app":
            saving = asyncio.create_task(skills.handle(
                "skills.save", {"name": "demo", "code": source("integer")}))
        else:
            tool = "edit_skill" if save == "chat" else "create_skill"
            saving = asyncio.create_task(chat(tool, name="demo", code=source("integer")))
        await install.running()
        changing = asyncio.create_task(skills.handle(
            "skills.config.set", {"name": "demo", "config": {"limit": "ten"}}))
        if save in ("app", "chat"):
            await refused(asyncio.wait_for(changing, 2), "busy", "still being saved")
        else:
            await refused(asyncio.wait_for(changing, 2), "not_found")
        install.release.set()
        await saving
        if save == "app":
            await refused(skills.handle("skills.config.set", {
                "name": "demo", "config": {"limit": "ten"}}),
                "bad_request", "invalid skill configuration")
        assert not manager._config_path("demo").exists()

        async def runs():
            return await manager.execute("demo", {}, requester_id=skills.owner_id)

        assert await runs() == "1"
        await skills.handle("skills.config.set", {"name": "demo", "config": {"limit": 5}})
        assert await runs() == "6"


async def test_nobody_sees_code_that_was_refused(graph, install):
    await graph.service.start()
    manager = graph.service.skill_manager
    posted = []
    chat = in_chat(manager, posted)
    with signed_in(graph) as skills:
        await skills.handle("skills.save", {"name": "demo", "code": code()})

        async def read_all():
            await chat("export_skill", name="demo")
            assert posted.pop() == (code().encode(), "demo.py")
            assert (await skills.handle("skills.get", {"name": "demo"}))["code"] == code()
            assert await manager.execute("demo", {}, requester_id=skills.owner_id) == "ok"

        saving = asyncio.create_task(skills.handle("skills.save", {
            "name": "demo", "code": packaged() + "raise ImportError('not installed')\n"}))
        await install.running()
        await read_all()
        restarted = SkillManager(str(manager.skills_dir), graph.executor)
        try:
            assert await restarted.execute("demo", {}, requester_id=skills.owner_id) == "ok"
        finally:
            restarted.close()
        install.release.set()
        await refused(saving, "bad_request", "Reverted to previous version")
        await read_all()
