"""Local Windows file operations and their boundary with Windows and POSIX over SSH."""

from __future__ import annotations

import codecs
import json
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.desktop.platform import windows_patch
from src.tools.apply_patch import parse_patch
from src.tools.windows_host.calls import WindowsCall, WindowsRead
from tests.test_desktop_windows_routes import executor, routes  # noqa: F401
from tests.test_windows_host_calls import _load_programs, assert_rename

PATCH = "*** Begin Patch\n*** Add File: new/one.txt\n+α\n*** End Patch\n"


@pytest.mark.parametrize("alias", ["pc", "unix"])
async def test_remote_reads_and_patches_use_the_shared_handler(routes, executor, alias):  # noqa: F811
    root = r"C:\project" if alias == "pc" else "/project"

    async def remote(host, request, *, machine_reply):
        assert host == alias and machine_reply
        if alias == "pc":
            if isinstance(request, WindowsRead):
                request.data = b"odin-file 0\nremote\r\nnext\n"
                return "", 0
            assert isinstance(request, WindowsCall)
            assert request.request["root"] == root
            assert json.loads(request.request["plan"]) == parse_patch(PATCH)
        elif "awk -v" in request:
            return "1: remote\r\n\n[returned 1-1, continue at start_line=2]", 0
        else:
            assert 'python3 "$runner"' in request
        return 'welcome{"ok":true,"changed":["new/one.txt"]}', 0

    tool = executor.files_docs_tools
    tool._run_on_host = remote
    assert await routes.handle_read_file(tool, {
        "path": root + "/one.txt", "host": alias, "lines": 1,
    }) == ("1: remote\r\n\n[returned 1-1, continue at start_line=2]", 0)
    assert await routes.handle_apply_patch(tool, {
        "root": root, "host": alias, "patch_text": PATCH,
    }) == ("Applied patch successfully:\n- new/one.txt", 0)


@pytest.mark.parametrize("bom, encoding", [
    (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be"),
])
async def test_local_powershell_file_decodes_only_for_numbered_reads(
    routes, executor, tmp_path, bom, encoding,  # noqa: F811
):
    path = tmp_path / "out.txt"
    path.write_bytes(bom + ("x" * 70000 + "\nα\r\nnext").encode(encoding))
    tool = executor.files_docs_tools
    tool._run_on_host = AsyncMock(side_effect=AssertionError("not a remote host"))
    params = {"host": "here", "path": str(path), "lines": 1}
    assert await routes.handle_read_file(tool, {**params, "start_line": 2}) == (
        "2: α\r\n\n[returned 2-2, continue at start_line=3]", 0)
    path.write_bytes(bom + "α\r\n".encode(encoding))
    assert await routes.handle_read_file(tool, {**params, "raw": True}) == (
        "Error: read_file raw mode requires UTF-8 text content.", 1)


async def test_local_patch_passes_the_plan_to_the_child(routes, executor, monkeypatch):  # noqa: F811
    run = AsyncMock(return_value=(0, '{"ok":true,"changed":["new/one.txt"]}'))
    monkeypatch.setattr(windows_patch, "run_patch", run)
    tool = executor.files_docs_tools
    tool._run_on_host = AsyncMock(side_effect=AssertionError("not a remote host"))
    assert await routes.handle_apply_patch(tool, {
        "root": r"C:\project", "host": "here", "patch_text": PATCH,
    }) == ("Applied patch successfully:\n- new/one.txt", 0)
    root, plan, timeout = run.await_args.args
    assert (root, json.loads(plan)) == (r"C:\project", parse_patch(PATCH))
    assert timeout == tool.config.command_timeout_seconds
    assert not executor.host_registry.has_active_leases("here")


@pytest.fixture
def local_patch(monkeypatch):
    # Exercise Desktop's native adapter with Odin's Win32 stubs, not the SSH payload.
    folder = Path(windows_patch.__file__).parent
    modules = _load_programs(monkeypatch, {
        name: (folder / f"{name}.py").read_text(encoding="utf-8")
        for name in ("win32", "windows_files", "windows_dirfd")
    }, folder=folder)
    shim = modules.windows_dirfd.WindowsOs()
    shim._folders[1] = PureWindowsPath("C:/project")
    shim._folders[2] = shim.folder(1) / "new"
    shim._created.add(str(shim.folder(2)).lower())
    modules.win32.CreateFileW.return_value = 42
    modules.win32.NtSetInformationFile.return_value = 0
    return shim, modules


@pytest.mark.parametrize("sharing_violation", [False, True])
def test_only_a_pinned_stage_in_a_created_folder_can_use_a_leaf(local_patch, sharing_violation):
    shim, modules = local_patch
    api = modules.win32
    if sharing_violation:
        busy = PermissionError("busy")
        busy.winerror = api.ERROR_SHARING_VIOLATION
        api.CreateFileW.side_effect = [busy, 42]
    shim.rename_noreplace("stage", "α.txt", src_dir_fd=2, dst_dir_fd=2)
    assert api.CreateFileW.call_args_list[0].args[2] == api.FILE_SHARE_READ | api.FILE_SHARE_WRITE
    if sharing_violation:
        api.NtSetInformationFile.assert_not_called()
        assert_rename(*api.SetFileInformationByHandle.call_args.args[2:], 2,
                      shim.folder(2) / "α.txt")
    else:
        api.SetFileInformationByHandle.assert_not_called()
        handle, _, buffer, size, kind = api.NtSetInformationFile.call_args.args
        assert (handle, kind) == (42, 65)
        assert_rename(buffer, size, 2, "α.txt")
    api.CloseHandle.assert_called_once_with(42)


def test_local_rollback_retires_nested_handles_before_removing_parents(local_patch, monkeypatch):
    shim, modules = local_patch
    shim._folders[3] = shim.folder(2) / "nested"
    shim._created.add(str(shim.folder(3)).lower())
    shim._registered = {(): 1, ("new",): 2, ("new", "nested"): 3}
    events = []
    modules.windows_dirfd.msvcrt.get_osfhandle.side_effect = lambda fd: fd + 100
    monkeypatch.setattr(modules.win32, "delete_by_handle", lambda h: events.append(("delete", h)))
    monkeypatch.setattr(modules.windows_dirfd, "os", SimpleNamespace(
        close=lambda fd: events.append(("close", fd))))
    shim.rmdir("nested", dir_fd=2)
    shim.rmdir("new", dir_fd=1)
    assert events == [("delete", 103), ("close", 3), ("delete", 102), ("close", 2)]
    assert shim._registered == {(): 1}
    assert shim._removed == {2, 3}
