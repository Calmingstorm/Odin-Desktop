"""Odin 4.46.1 patch payloads: exact portable command and isolated machine reply."""
from unittest.mock import AsyncMock

import pytest

from src.tools.handlers import files_docs
from tests.desktop_adapters.tools_cases import load_suite, owner_fixture

_payload = load_suite("test_apply_patch_payload")


@pytest.fixture(autouse=True)
def desktop_owner(tmp_path_factory):
    with owner_fixture(tmp_path_factory.mktemp("desktop-patch-owner")):
        yield


@pytest.mark.parametrize("host", ["local", "remote"])
async def test_small_command_identical_to_master_with_portable_chmod(host):
    ex = _payload.executor(host)
    ex._run_on_host = AsyncMock(return_value=('{"ok":true,"changed":[]}', 0))
    text = _payload.patch("hello 'quoted' λ")
    root = "/tmp/root 'with spaces' λ"
    await files_docs.FilesDocsTools._handle_apply_patch(
        ex, dict(host=host, root=root, patch_text=text)
    )
    ex._run_on_host.assert_awaited_once_with(
        host, _payload.master_command(root, text), machine_reply=True
    )


async def test_compressed_budget_equality_and_one_byte_over(monkeypatch, tmp_path):
    ex = _payload.executor()
    ex._run_on_host = AsyncMock(return_value=('{"ok":true,"changed":[]}', 0))
    text = _payload.patch("x" * 48000)
    inp = dict(host="local", root=str(tmp_path), patch_text=text)
    await files_docs.FilesDocsTools._handle_apply_patch(ex, inp)
    command = ex._run_on_host.call_args.args[1]
    assert "zlib.decompress" in command
    size = len(command.encode())
    monkeypatch.setattr(files_docs, "_APPLY_PATCH_COMMAND_MAX_BYTES", size)
    ex._run_on_host.reset_mock()
    _, code = await files_docs.FilesDocsTools._handle_apply_patch(ex, inp)
    assert code == 0
    ex._run_on_host.assert_awaited_once_with("local", command, machine_reply=True)
    monkeypatch.setattr(files_docs, "_APPLY_PATCH_COMMAND_MAX_BYTES", size - 1)
    ex._run_on_host.reset_mock()
    result, code = await files_docs.FilesDocsTools._handle_apply_patch(ex, inp)
    assert code == 1
    assert f"is {size} bytes; limit is {size - 1} bytes" in result
    ex._run_on_host.assert_not_awaited()
    assert list(tmp_path.iterdir()) == []
