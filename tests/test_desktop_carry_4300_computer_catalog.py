"""Odin 4.27.0's backend-specific computer catalog, fed Desktop's runtime settings.

Odin narrows the computer tools to the configured session (`computer_definitions(settings)`):
an isolated environment requires `start.app`, an existing session forbids it. Desktop always
attaches to the user's running X11 session (computer_binding._prepare_x11), while a profile's
saved `computer.environment` keeps Config's default, "isolated". Describing the saved value
made the model send `app`, which the attached backend refuses
(`isolated_request_conflicts_with_existing_session`), so no task could start. The engine's
catalog now describes the computer owner's published runtime settings.
"""
from copy import deepcopy

import pytest

from src.computer.controller import ComputerController
from src.computer.store import ComputerStore
from src.desktop.computer_binding import ComputerForegroundBinding
from tests.test_desktop_engine_services import graph as engine_graph

graph = engine_graph  # the real Desktop engine services graph


def start_shape(deps):
    deps.tool_catalog.invalidate()
    tool = next(row for row in deps.tool_catalog.merged_definitions()
                if row["name"] == "computer_session")
    return tool["input_schema"]["oneOf"][0]


@pytest.mark.asyncio
async def test_the_engine_catalog_describes_the_attached_session(graph, tmp_path):
    requests, engine, _provider, _transcript, _cid = graph
    deps = engine.deps
    config = deps.get_config()
    config.computer.enabled = True
    assert config.computer.environment == "isolated"  # the saved default
    store = ComputerStore(tmp_path / "computer.sqlite3", tmp_path / "evidence")
    controller = ComputerController(store, lambda _: None, lambda _: False, enabled=True)
    facade = ComputerForegroundBinding(requests, config=config, controller=controller)
    facade._readiness = lambda: {"foreground_available": True}
    requests.computer_foreground = deps.native_owners["computer"] = facade
    try:
        # Before an attach the facade holds the saved settings: an isolated start.
        assert facade.published_settings.environment == "isolated"
        assert "app" in start_shape(deps).get("required", [])
        # What _prepare_x11 does on a real attach: the runtime settings become the session's.
        runtime = deepcopy(facade.settings)
        runtime.platform, runtime.environment = "x11", "existing_session"
        facade.settings = runtime
        shape = start_shape(deps)
        # A bare start attaches; an isolated app request is not offered.
        assert shape["properties"]["app"] is False
        assert "app" not in shape.get("required", [])
        # Unpublished, the computer tools are not served at all.
        facade._readiness = lambda: {"foreground_available": False}
        assert facade.published_settings is None
    finally:
        await controller.close()
        store.close()


@pytest.mark.asyncio
async def test_a_warm_cache_never_advertises_unpublished_computer_tools(graph, tmp_path):
    """Odin's PR #165 review: the engine catalog rechecks its cached merge against the live
    backend filter, so tools whose binding is unpublished right now (mid re-enable) vanish
    without a cache refresh."""
    requests, engine, _provider, _transcript, _cid = graph
    deps = engine.deps
    config = deps.get_config()
    config.computer.enabled = True
    store = ComputerStore(tmp_path / "computer.sqlite3", tmp_path / "evidence")
    controller = ComputerController(store, lambda _: None, lambda _: False, enabled=True)
    facade = ComputerForegroundBinding(requests, config=config, controller=controller)
    facade._readiness = lambda: {"foreground_available": True}
    requests.computer_foreground = deps.native_owners["computer"] = facade
    names = ("computer_session", "computer_observe", "computer_act")
    try:
        deps.tool_catalog.invalidate()
        warm = {row["name"] for row in deps.tool_catalog.merged_definitions()}
        assert set(names) <= warm and deps.tool_catalog.cached is not None
        # Unpublished now; the cache is NOT invalidated (an in-flight turn's next call).
        facade._readiness = lambda: {"foreground_available": False}
        served = {row["name"] for row in deps.tool_catalog.merged_definitions()}
        assert not set(names) & served
        assert deps.tool_catalog.cached is not None  # the cache itself was kept
        # Published again: the same cached merge serves them once more.
        facade._readiness = lambda: {"foreground_available": True}
        assert set(names) <= {row["name"] for row in deps.tool_catalog.merged_definitions()}
    finally:
        await controller.close()
        store.close()
