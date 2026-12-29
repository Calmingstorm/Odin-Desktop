"""Audited neutral inherited tools with authentic module-local Desktop setup.

Adapt imports, the synthetic reader identity and the SSH subprocess fixture.
Assertions, test signatures and parameter decorators remain the frozen upstream corpus.
"""

from __future__ import annotations

import ast
import re
from asyncio.subprocess import PIPE
from types import ModuleType

from tests.desktop_adapters.tools_cases import (
    ROOT,
    corpus,
    frozen_source,
    owner_id,
)
from tests.desktop_adapters.tools_cases import (
    ToolExecutor as OwnerExecutor,
)

CORPUS_SELECTIONS = {
    "test_read_file_ranges": None,
    "test_read_file_delivery_budget": None,
    "test_output_delivery_retention": None,
    "test_backoff": None,
    "test_successful_retry_provenance": [
        # Odin 4.21.0 (PR #672) never sends a remote user command twice once it may have been
        # dispatched, so it rewrote the two run_command re-send cases; their 4.21.0 forms run in
        # tests/test_desktop_odin_4210_cases.py.
        "test_real_read_file_executor_recovery_settlement",
        "test_real_read_file_error_like_content_does_not_recover",
    ],
    "test_output_authorization": [
        "test_nested_capture_collects_child_hosts_without_leaking",
        "test_static_tool_scope_intersects_live_scope",
    ],
    "test_bulkhead": ["TestExecutorBulkheadIntegration"],
    "test_tool_timeouts": ["TestExecutorPerToolTimeout"],
}


class ToolExecutor(OwnerExecutor):
    """Retain real owner, sealed permissions and explicit persisted host grants."""


class ImportSurfaces(ast.NodeTransformer):
    def visit_ImportFrom(self, node):
        if node.module != "src.tools.executor":
            return node
        executor = [alias for alias in node.names if alias.name == "ToolExecutor"]
        other = [alias for alias in node.names if alias.name != "ToolExecutor"]
        result = []
        if executor:
            result.append(
                ast.ImportFrom(
                    module="tests.desktop_adapters.tools_extra",
                    names=executor,
                    level=0,
                )
            )
        if other:
            result.append(ast.ImportFrom(module=node.module, names=other, level=0))
        return [ast.copy_location(item, node) for item in result]

    def visit_keyword(self, node):
        if (
            node.arg == "user_id"
            and isinstance(node.value, ast.Constant)
            and node.value.value == "reader"
        ):
            node.value = ast.Call(
                func=ast.Name(id="desktop_fixture_owner_id", ctx=ast.Load()),
                args=[],
                keywords=[],
            )
        return self.generic_visit(node)


def adapted_tree(name):
    """Verify complete source corpus before selecting the audited cases."""
    if name not in CORPUS_SELECTIONS:
        raise ValueError("suite has not been audited")
    path = f"tests/{name}.py"
    source = frozen_source(path)
    original = ast.parse(source, filename=path)
    transformed = ImportSurfaces().visit(ast.parse(source, filename=path))
    if corpus(original) != corpus(transformed):
        raise AssertionError("assertion or parameter/case corpus changed")
    selection = CORPUS_SELECTIONS[name]
    if selection is not None:
        transformed.body = [
            node
            for node in transformed.body
            if not (
                isinstance(node, ast.ClassDef)
                and node.name.startswith("Test")
                or isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name.startswith("test_")
            )
            or node.name in selection
        ]
    return ast.fix_missing_locations(transformed)


def _machine_reply_clients(fake_clients):
    """Keep the frozen spawn/cleanup checks; emulate the remote shell's per-call marker."""
    def install(monkeypatch, *clients):
        spawn = fake_clients(monkeypatch, *clients)
        original_spawn = spawn.side_effect

        async def framed_spawn(*args, **kwargs):
            client = await original_spawn(*args, **kwargs)
            if kwargs["stderr"] == PIPE:
                marker = re.search(r"printf '\\n(odin-reply-[0-9a-f]+)\\n'", args[-1])
                assert marker is not None
                boundary = f"\n{marker[1]}\n".encode()
                communicate = client.communicate

                async def framed_communicate():
                    stdout, _ = await communicate()
                    return boundary + stdout, b""

                client.communicate = framed_communicate
            return client

        spawn.side_effect = framed_spawn
        return spawn

    return install


def load_suite(name):
    tree = adapted_tree(name)
    module = ModuleType(f"desktop_extra_frozen_{name}")
    module.__file__ = str(ROOT / f"tests/{name}.py")
    module.desktop_fixture_owner_id = owner_id
    exec(compile(tree, module.__file__, "exec"), module.__dict__)
    if name == "test_successful_retry_provenance":
        module._fake_clients = _machine_reply_clients(module._fake_clients)
    return module


def export_suite(namespace, name):
    module = load_suite(name)
    for key, value in vars(module).items():
        if key.startswith("test_"):
            namespace[f"test_{name}_{key[5:]}"] = value
        elif key.startswith("Test"):
            namespace[f"Test_{name}_{key}"] = value
