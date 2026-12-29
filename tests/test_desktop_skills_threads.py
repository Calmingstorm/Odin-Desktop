"""Skill setup runs once, on the thread used by each Desktop entry point."""
from __future__ import annotations

import asyncio
import sqlite3
import sys
import threading
from contextlib import asynccontextmanager, closing
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.desktop.authority import OwnerAuthority
from src.desktop.management import MethodError
from src.discord.native_tools.skills_tools import SkillTools
from src.tools import skill_manager as runtime
from tests.test_desktop_core_lifecycle import profile, request
from tests.test_desktop_odin_4410_skills_owner import (
    in_chat,
    install,  # noqa: F401 - pytest fixture
    packaged,
    refused,
    signed_in,
)
from tests.test_desktop_skill_package_exit import running_core, write_package
from tests.test_desktop_skills import code
from tests.test_desktop_skills import graph as graph


def database(name="demo", value=42):
    return (
        "import sqlite3\n"
        "db = sqlite3.connect(':memory:')\n"
        + packaged(name, body=f"return str(db.execute('select {value}').fetchone()[0])")
        + "SKILL_DEFINITION['dependencies'] = ['dynamic']\n"
    )


@pytest.mark.parametrize("entry", ["start", "composed", "save", "edit", "reload",
                                   "create_skill", "edit_skill", "install_skill"])
async def test_sqlite_on_execution_thread_and_qualify_in_worker(graph, monkeypatch, entry):
    service = graph.service
    folder = graph.settings.paths.data_dir / "skills"
    folder.mkdir()
    source = database()
    if entry in ("start", "composed"):
        (folder / "demo.py").write_text(source)
    if entry == "composed":
        service.skill_manager = runtime.SkillManager(str(folder), graph.executor, defer_load=True)
        assert not service.skill_manager.has_skill("demo")

    owner_thread = threading.get_ident()
    workers, imports, closes = [], [], []
    validate = runtime.validate_skill_definition

    def resolve(deps, target):
        workers.append((deps, threading.get_ident()))
        return [], [], []

    def check(definition):
        workers.append(("schema", threading.get_ident()))
        validate(definition)

    class Connection(sqlite3.Connection):
        def close(self):
            super().close()
            closes.append(threading.get_ident())

    def record_import(*args):
        imports.append(threading.get_ident())
        return connect(*args, factory=Connection)

    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", record_import)
    monkeypatch.setattr(runtime, "resolve_dependencies", resolve)
    monkeypatch.setattr(runtime, "validate_skill_definition", check)
    await service.start()
    await service.start()
    with signed_in(graph):
        if entry in ("edit", "edit_skill", "reload"):
            await service.handle("skills.save", {"name": "demo", "code": code()})
            workers.clear()
        if entry == "reload":
            (folder / "demo.py").write_text(source)
            await service.reload()
        elif entry in ("save", "edit"):
            await service.handle("skills.save", {"name": "demo", "code": source})
        elif entry in ("create_skill", "edit_skill"):
            assert "successfully" in await in_chat(service.skill_manager)(
                entry, name="demo", code=source)
        elif entry == "install_skill":
            monkeypatch.setattr("src.tools.safe_fetch.safe_fetch", AsyncMock(
                return_value=SimpleNamespace(status=200, body=source.encode())))
            assert "successfully" in await in_chat(service.skill_manager)(
                entry, url="https://example.com/demo.py")
        assert len(imports) == 1
        if entry in ("composed", "install_skill"):
            assert imports[0] == owner_thread
        else:
            assert imports[0] != owner_thread
        assert not closes
        expected = ["schema"] if entry == "install_skill" else []  # static URL preflight
        assert [label for label, _ in workers] == [*expected, ["anything"], "schema", ["dynamic"]]
        assert all(thread != owner_thread for _, thread in workers)
        assert await service.handle("skills.test", {"name": "demo"}) == {
            "result": "42", "is_error": False}
        module = sys.modules[service.skill_manager._skills["demo"].module_name]
        module.db.close()


@asynccontextmanager
async def saved_skill(tmp_path, source):
    # Seed an existing profile before Core composes the shared chat/settings manager.
    location = profile(tmp_path)
    paths = location[0]
    OwnerAuthority(paths, app_bootstrap=True)
    folder = paths.data_dir / "skills"
    folder.mkdir()
    (folder / "demo.py").write_text(source)
    async with running_core(*location) as connection:
        yield connection


@pytest.fixture(params=["future", "web-session", "factory", "direct", "default", "cursor"])
def bound_skill(request, tmp_path):
    """Keep a resource from module initialization until the user clicks Test."""
    if request.param == "future":
        return """import asyncio
loop = asyncio.get_running_loop()
ready = loop.create_future()
loop.call_soon(ready.set_result, 'blue')
""" + code(body="return await ready")
    if request.param == "web-session":
        # A real client session needs a running loop. Don't send any requests.
        return """import aiohttp
session = aiohttp.ClientSession(headers={'Color': 'blue'})
""" + code(body="async with session:\n        return session.headers['Color']")

    catalog = tmp_path / "catalog.sqlite"
    with closing(sqlite3.connect(catalog)) as db:
        db.execute("create table colors as select 'blue' as color")
        db.commit()

    def query(setup, *, rows="db", key=0):
        imports = f"import sqlite3\nfrom contextlib import closing\npath = {str(catalog)!r}\n"
        return imports + setup + "\n" + code(
            body="with closing(db):\n"
                 f"        return {rows}.execute('select color from colors').fetchone()[{key!r}]")

    if request.param == "factory":
        return query("""class Catalog(sqlite3.Connection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.row_factory = sqlite3.Row
        self.execute('pragma foreign_keys=on')
db = sqlite3.connect(path, factory=Catalog)""", key="color")
    if request.param == "cursor":
        return query("db = sqlite3.Connection(path)\nrows = db.cursor()", rows="rows")
    if request.param == "direct":
        return query("db = sqlite3.Connection(path)")
    return query("db = sqlite3.connect(path)")


async def test_saved_skill_keeps_its_resource_on_the_engine(tmp_path, bound_skill):
    async with saved_skill(tmp_path, bound_skill) as (core, reader, writer):
        manager = core.engine.deps.skill_manager
        assert manager.has_skill("demo"), manager.definition_errors
        reply = await request(reader, writer, "skills.test", {"name": "demo"})
        assert reply["ok"], reply
        assert reply["result"] == {"result": "blue", "is_error": False}


async def test_link_install_keeps_its_resource_on_the_engine(graph, monkeypatch, bound_skill):
    response = SimpleNamespace(status=200, body=bound_skill.encode())
    monkeypatch.setattr("src.tools.safe_fetch.safe_fetch", AsyncMock(return_value=response))
    with signed_in(graph) as service:
        await service.start()
        installed = await in_chat(service.skill_manager)(
            "install_skill", url="https://example.com/demo.py")
        assert "successfully" in installed, installed
        assert await service.handle("skills.test", {"name": "demo"}) == {
            "result": "blue", "is_error": False}


async def test_start_installs_in_worker_then_runs_once_on_engine(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    installers = []

    def install_package(target, argv, *, timeout, env=None):
        installers.append(threading.get_ident())
        write_package(target, 1, "runs = []\n")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("src.desktop.skill_install.run_pip", install_package)
    source = """import threading
from skill_exit_fixture import runs
runs.append(threading.get_ident())
""" + code(dependencies=["skill-exit-fixture"], body="return str(runs)")
    async with saved_skill(tmp_path, source) as (_, reader, writer):
        owner = threading.get_ident()
        assert installers and owner not in installers
        reply = await request(reader, writer, "skills.test", {"name": "demo"})
        assert reply["ok"], reply
        assert reply["result"] == {"result": str([owner]), "is_error": False}


async def test_broken_saved_skill_does_not_prevent_startup(tmp_path):
    source = "raise RuntimeError('unavailable')\n" + code()
    async with saved_skill(tmp_path, source) as (core, reader, writer):
        assert (await request(reader, writer, "status.get"))["ok"]
        manager = core.engine.deps.skill_manager
        assert not manager.has_skill("demo")
        assert manager.definition_errors["demo.py"].startswith("RuntimeError")


async def test_sqlite_startup_records_one_entry(graph, tmp_path):
    path = tmp_path / "history.sqlite"
    folder = graph.settings.paths.data_dir / "skills"
    folder.mkdir()
    (folder / "demo.py").write_text(
        f"import sqlite3\ndb = sqlite3.connect({str(path)!r})\n"
        "db.execute('create table if not exists history(event)')\n"
        "db.execute(\"insert into history values ('startup')\")\ndb.commit()\ndb.close()\n"
        + code())
    with signed_in(graph) as service:
        await service.start()
        assert await service.handle("skills.test", {"name": "demo"}) == {
            "result": "ok", "is_error": False}
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("select event from history").fetchall() == [("startup",)]


async def test_sqlite_startup_preserves_cached_helper_connection(graph, monkeypatch):
    helper = ModuleType("skill_cache_helper")
    monkeypatch.setitem(sys.modules, helper.__name__, helper)
    folder = graph.settings.paths.data_dir / "skills"
    folder.mkdir()
    (folder / "demo.py").write_text("from skill_cache_helper import db\n" + code(
        body="return db.execute('select color from colors').fetchone()[0]"))
    with closing(sqlite3.connect(":memory:", check_same_thread=False)) as db:
        db.execute("create table colors as select 'blue' as color")
        helper.db = db
        with signed_in(graph) as service:
            await service.start()
            assert await service.handle("skills.test", {"name": "demo"}) == {
                "result": "blue", "is_error": False}


@pytest.mark.parametrize("setup", [
    "from sqlite3 import dbapi2\npool = {'db': dbapi2.connect(':memory:')}",
    "import asyncio\nfrom sqlite3 import connect\nasync def open_db():\n"
    "    return connect(':memory:')\npool = {'db': asyncio.run(open_db())}",
    "import sqlite3\npool = {'db': sqlite3.connect(':memory:', 5.0, 0, '', False)}",
], ids=["dbapi2", "asyncio-run", "positional"])
async def test_sqlite_setup_connection_inside_pool(graph, setup):
    source = setup + "\nfrom contextlib import closing\n" + code(
        body="with closing(pool['db']) as db:\n"
             "        return str(db.execute('select 7').fetchone()[0])")
    with signed_in(graph) as service:
        await service.start()
        await service.handle("skills.save", {"name": "demo", "code": source})
        assert await service.handle("skills.test", {"name": "demo"}) == {
            "result": "7", "is_error": False}


@pytest.mark.parametrize("entry", ["startup", "saved"])
async def test_sqlite_class_connector_does_not_bind_self(graph, entry):
    source = """import sqlite3
from contextlib import closing
class Catalog:
    connect = sqlite3.connect
    def read(self):
        with closing(self.connect(':memory:')) as db:
            return str(db.execute('select 7').fetchone()[0])
"""
    if entry == "startup":
        folder = graph.settings.paths.data_dir / "skills"
        folder.mkdir()
        (folder / "demo.py").write_text(
            source + "value = Catalog().read()\n" + code(body="return value"))
    with signed_in(graph) as service:
        await service.start()
        if entry == "saved":
            source += code(body="return Catalog().read()")
            await service.handle("skills.save", {"name": "demo", "code": source})
        assert await service.handle("skills.test", {"name": "demo"}) == {
            "result": "7", "is_error": False}


async def test_sqlite_setup_preserves_custom_factory_arguments(graph):
    source = """import sqlite3
from contextlib import closing
class CatalogConnection(sqlite3.Connection):
    def __init__(self, database, *, factory):
        super().__init__(database)
        self.row_factory = sqlite3.Row
with closing(sqlite3.connect(':memory:', factory=CatalogConnection)) as db:
    color = db.execute("select 'blue' as color").fetchone()['color']
""" + code(body="return color")
    with signed_in(graph) as service:
        await service.start()
        await service.handle("skills.save", {"name": "demo", "code": source})
        assert await service.handle("skills.test", {"name": "demo"}) == {
            "result": "blue", "is_error": False}


async def test_sqlite_explicit_thread_check_and_normal_default_outside_setup(graph):
    source = "import sqlite3\ndb = sqlite3.connect(':memory:', check_same_thread=True)\n" + code(
        body="return str(db.execute('select 7').fetchone()[0])")
    with signed_in(graph) as service:
        await service.start()
        await service.handle("skills.save", {"name": "demo", "code": source})
        reply = await service.handle("skills.test", {"name": "demo"})
        assert reply["is_error"] and "thread" in reply["result"]
        with closing(sqlite3.connect(":memory:")) as db:
            with pytest.raises(sqlite3.ProgrammingError, match="thread"):
                await asyncio.to_thread(db.execute, "select 7")


@pytest.mark.parametrize("existing", [False, True], ids=["create", "edit"])
async def test_failed_save_records_load_reason_until_wrong_name_or_success(graph, existing):
    await graph.service.start()
    manager = graph.service.skill_manager
    path = manager.skills_dir / "demo.py"
    with signed_in(graph) as service:
        async def save(source):
            return await service.handle("skills.save", {"name": "demo", "code": source})

        if existing:
            await save(code())
        await refused(save("raise ImportError('private details')"), "bad_request", "failed to load")
        assert manager.definition_errors == {
            "demo.py": "ImportError: invalid skill definition or module"}
        assert [row["name"] for row in manager.list_skills()] == (["demo"] if existing else [])
        await refused(save(code("other")), "bad_request", "doesn't match")
        assert not manager.definition_errors
        assert (path.read_text() if path.exists() else None) == (code() if existing else None)
        assert not manager.has_skill("other")

        await refused(save("bad syntax"), "bad_request", "failed to load")
        assert manager.definition_errors["demo.py"].startswith("SyntaxError:")
        await save(code())
        assert manager.has_skill("demo") and not manager.definition_errors


async def test_slow_import_leaves_loop_free_and_sqlite_on_owner(graph, tmp_path, monkeypatch):
    module = "slow_skill_dependency"
    (tmp_path / f"{module}.py").write_text("import time\ntime.sleep(0.5)\nvalue = 42\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    service = graph.service
    await service.start()
    source = (f"from {module} import value\nimport sqlite3\ndb = sqlite3.connect(':memory:')\n"
              + code(body="return str(db.execute('select ?', (value,)).fetchone()[0])"))
    loop = asyncio.get_running_loop()
    with signed_in(graph):
        try:
            ticks = [loop.time()]
            save = asyncio.create_task(service.handle(
                "skills.save", {"name": "demo", "code": source}))
            while not save.done():
                await asyncio.sleep(0.01)
                ticks.append(loop.time())
            await save
            assert ticks[-1] - ticks[0] >= 0.5
            assert max(b - a for a, b in zip(ticks, ticks[1:], strict=False)) < 0.25
            assert (await service.handle("skills.test", {"name": "demo"}))["result"] == "42"
            sys.modules[service.skill_manager._skills["demo"].module_name].db.close()
        finally:
            sys.modules.pop(module, None)


async def test_reads_and_dispatch_keep_last_complete_reload(graph, install):  # noqa: F811
    service = graph.service
    await service.start()
    manager = service.skill_manager
    with signed_in(graph):
        await service.handle("skills.save", {"name": "demo", "code": code()})
        old = await service.handle("skills.list", {})
        slot = manager._skills["demo"].module_name
        module = sys.modules[slot]
        (manager.skills_dir / "demo.py").write_text(code(body="return 'changed'"))
        (manager.skills_dir / "aaa.py").write_text("not valid python")
        (manager.skills_dir / "zzz.py").write_text(packaged("zzz"))
        task = asyncio.create_task(service.reload())
        try:
            await install.running()
            assert await service.handle("skills.list", {}) == old == service.list_skills()
            assert [d["name"] for d in service.get_tool_definitions()] == ["demo"]
            assert sys.modules[slot] is module
            assert (await service.handle("skills.get", {"name": "demo"}))["code"] == code()
            assert manager.export_skill("demo") == (code().encode(), "demo.py")
            assert await manager.execute("demo", {}, requester_id=service.owner_id) == "ok"
            await refused(asyncio.wait_for(service.handle(
                "skills.save", {"name": "demo", "code": code()}), 2), "busy", "reloaded")
        finally:
            install.release.set()
            await task
        assert sys.modules[slot] is not module
        assert {s["name"]: s["status"] for s in service.list_skills()} == {
            "aaa": "error", "demo": "loaded", "zzz": "loaded"}
        assert await manager.execute("demo", {}, requester_id=service.owner_id) == "changed"


@pytest.mark.parametrize("existing", [True, False])
async def test_parallel_page_saves_share_native_reservations(graph, install, existing):  # noqa: F811
    service = graph.service
    await service.start()
    with signed_in(graph):
        if existing:
            await service.handle("skills.save", {"name": "demo", "code": code()})
        first = packaged(body="return 'accepted'")
        task = asyncio.create_task(service.handle("skills.save", {"name": "demo", "code": first}))
        try:
            await install.running()
            await refused(asyncio.wait_for(service.handle(
                "skills.save", {"name": "demo", "code": code()}), 2), "busy", "still being saved")
            await asyncio.wait_for(service.handle(
                "skills.save", {"name": "other", "code": code("other")}), 2)
            assert (await asyncio.wait_for(service.handle(
                "skills.config.get", {"name": "other"}), 2))["config"] == {}
        finally:
            install.release.set()
            await task
        assert (await service.handle("skills.get", {"name": "demo"}))["code"] == first


@pytest.mark.parametrize("chat", [False, True])
async def test_close_drains_even_a_cancelled_chat_worker(graph, install, chat):  # noqa: F811
    service = graph.service
    await service.start()
    manager = service.skill_manager
    with signed_in(graph):
        args = {"name": "demo", "code": packaged()}
        saving = asyncio.create_task(in_chat(manager)("create_skill", **args) if chat
                                     else service.handle("skills.save", args))
        await install.running()
        saving.cancel()
        closing = asyncio.create_task(service.close())
        try:
            if chat:
                with pytest.raises(asyncio.CancelledError):
                    await saving
            await asyncio.sleep(0)
            assert not closing.done()
            await refused(service.handle("skills.list", {}), "unavailable")
        finally:
            install.release.set()
            await asyncio.wait_for(closing, 5)
        if not chat:
            with pytest.raises(asyncio.CancelledError):
                await saving
        assert not manager._reserved and not manager.has_skill("demo")
        assert manager._module_prefix + "demo" not in sys.modules
        assert (manager.skills_dir / "demo.py").read_text() == args["code"]
        assert isinstance(manager.create_skill("late", code("late")), runtime.SkillBusy)
        with pytest.raises(MethodError):
            await service.start()


async def test_stopped_chat_invalidates_caches_after_publication(graph, install):  # noqa: F811
    await graph.service.start()
    manager = graph.service.skill_manager
    published = asyncio.Event()
    prompt = SimpleNamespace(cached_skills_text="old")
    observations = []

    def invalidate():
        observations.append((threading.get_ident(), manager.has_skill("demo")))
        published.set()

    tools = SkillTools(skill_manager=manager, tool_catalog=SimpleNamespace(invalidate=invalidate),
                       prompt_builder=prompt)
    task = asyncio.create_task(tools.dispatch(
        "create_skill", {"name": "demo", "code": packaged()}, message=SimpleNamespace(),
        user_id="fixture", skill_file_delivery="send", effects=SimpleNamespace()))
    try:
        await install.running()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not observations
    finally:
        install.release.set()
    await asyncio.wait_for(published.wait(), 5)
    assert observations == [(threading.get_ident(), True)]
    assert prompt.cached_skills_text is None
