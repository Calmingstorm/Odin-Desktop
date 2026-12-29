"""Hosts panel validation and owner tool dispatch from Windows to another PC."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.config.schema import ToolHost, ToolsConfig
from src.desktop.authority import OwnerAuthority
from src.desktop.platform import current_platform
from src.permissions.manager import PermissionManager
from src.tools.builtin_policy import BuiltinToolPolicy
from src.tools.executor import ToolExecutor
from src.tools.handlers.audio_source import prepare_audio, validate_audio_args
from src.tools.hosts import HostEnrollmentManager, HostRegistry, HostTrustError
from src.tools.windows_host import transport


@pytest.mark.parametrize("field, value, reason", [
    ("alias", "9desk", "alias must start with a letter"),
    ("address", "ops@localhost", "address is not a plain hostname or IP address"),
    ("address", "local..host", "address is not a valid hostname or IP address"),
    ("ssh_user", "-ops", "ssh_user is invalid"),
    ("os", "unknown", "os must be 'linux', 'macos' or 'windows'"),
    ("port", True, "port must be an integer between 1 and 65535"),
    ("trust_mode", "unknown", "trust_mode must be legacy, pinned, ca, or tofu"),
])
async def test_hosts_panel_identifies_the_bad_field_before_a_scan(
    tmp_path, monkeypatch, field, value, reason,
):
    registry = HostRegistry({}, trust_dir=tmp_path / "trust")
    manager = HostEnrollmentManager(registry)
    scan = AsyncMock(return_value=())
    monkeypatch.setattr(manager, "scan", scan)
    form = {"alias": "desk", "address": "localhost", "os": "windows", "confirm_local": True}
    form[field] = value
    alias = form.pop("alias")
    with pytest.raises(HostTrustError, match=reason):
        await manager.prepare(alias, form, allow_tofu=False)
    scan.assert_not_awaited()
    assert registry.get(alias) is None


async def test_hosts_panel_keeps_a_local_account_spelling_on_edit(tmp_path):
    host = ToolHost(address="localhost", os="windows", ssh_user="build-")
    registry = HostRegistry({"desk": host}, trust_dir=tmp_path / "trust")
    candidate = await HostEnrollmentManager(registry).prepare(
        "desk", {**host.model_dump(), "description": "Updated", "confirm_local": True},
        existing=host, allow_tofu=False,
    )
    assert (candidate.address, candidate.os) == ("localhost", "windows")
    assert candidate.ssh_user == "build-"
    assert candidate.description == "Updated" and candidate.local_confirmed


async def test_audio_on_an_unknown_legacy_system_stops_before_ssh(tmp_path, monkeypatch):
    # Older configs may contain arbitrary system names, even though the Hosts
    # panel no longer accepts them on a new entry.
    host = ToolHost(address="archive.test", os="freebsd")
    registry = HostRegistry({"archive": host}, trust_dir=tmp_path / "trust")
    executor = SimpleNamespace(
        _host_access=None, _current_user_id="owner",
        acquire_host_for_user=lambda alias, owner: registry.acquire(alias),
    )
    spawn = AsyncMock(side_effect=AssertionError("unexpected SSH connection"))
    monkeypatch.setattr("asyncio.create_subprocess_exec", spawn)
    request = {"host": "archive", "path": "/media/voice.wav"}
    reason = "Managed audio file reads require a Linux, macOS or Windows host"
    with pytest.raises(ValueError, match=reason):
        await prepare_audio(executor, request, validate_audio_args(request))
    spawn.assert_not_awaited()
    assert not registry.has_active_leases("archive")


@pytest.fixture
def pc(tmp_path, monkeypatch):
    """Use the real owner, inventory, handler table and leases; stop at the SSH transport."""
    paths = current_platform().profile_paths(environ={"LOCALAPPDATA": str(tmp_path)}, home=tmp_path)
    authority = OwnerAuthority(paths)
    permissions = PermissionManager(authority)
    host = ToolHost(address="pc.test", ssh_user="ops", os="windows", port=2222)
    config = ToolsConfig(
        hosts={"pc": host}, ssh_pool={"enabled": False}, recovery={"enabled": False},
        ssh_key_path=str(paths.secrets_dir / "id"),
        ssh_known_hosts_path=str(paths.secrets_dir / "known_hosts"),
        audit_log_path=str(paths.data_dir / "audit.jsonl"),
    )
    executor = ToolExecutor(config=config, permission_manager=permissions, profile_paths=paths)
    names = ("run_command", "http_probe")
    ready = {name: callable(executor._resolve_handler(name)) for name in names}
    policy = BuiltinToolPolicy(lambda: SimpleNamespace(tools=config), lambda: ready)
    executor.set_builtin_policy(policy)
    # Even with a pool available, Windows OpenSSH cannot use ControlMaster.
    executor.ssh_pool = object()
    connection = AsyncMock()
    monkeypatch.setattr(transport, "run_windows_command", connection)
    # A routing regression must not fall through to a real shell or SSH client.
    unexpected = AsyncMock(side_effect=AssertionError("wrong transport"))
    monkeypatch.setattr("src.desktop.platform.windows_tools.remote_ssh", unexpected)
    monkeypatch.setattr("src.desktop.platform.windows_tools.run_local_command", unexpected)
    monkeypatch.setattr("src.desktop.platform.windows_helpers.run_argv", unexpected)

    async def dispatch(name, **fields):
        owner = authority.authenticate_local(peer_uid=authority.owner_uid)
        token = permissions.set_request_owner(owner)
        try:
            result = await executor.execute(name, {"host": "pc", **fields}, user_id=owner.owner_id)
        finally:
            permissions.reset_request_owner(token)
        assert not executor.host_registry.has_active_leases("pc")
        unexpected.assert_not_awaited()
        connection.assert_awaited_once()
        assert connection.await_args.kwargs["pool"] is None
        target, text = connection.await_args.args
        assert (target.address, target.ssh_user, target.port) == ("pc.test", "ops", 2222)
        return result, text

    try:
        yield dispatch, connection
    finally:
        authority.release_runtime()


async def test_run_command_returns_the_named_pcs_output(pc):
    dispatch, connection = pc
    connection.return_value = (0, "REMOTE-PC")
    result, text = await dispatch("run_command", command="$env:COMPUTERNAME")
    assert text == "$env:COMPUTERNAME"
    assert result.ok and result.exit_code == 0 and result.output == "REMOTE-PC"


@pytest.mark.parametrize("code, reply", [(0, "HTTP/1.1 200 OK"), (7, "status_code 000")])
async def test_http_probe_preserves_quoted_headers_and_the_remote_curl_exit(pc, code, reply):
    dispatch, connection = pc
    connection.return_value = (code, reply)
    url = "https://192.0.2.10/status?a=1&b=2"
    result, text = await dispatch(
        "http_probe", url=url, headers=[{"name": "X-Note", "value": "it's \"ready\""}],
    )
    assert text.endswith(r'| & "$env:SystemRoot\System32\curl.exe" -K -')
    assert f'url = "{url}"' in text
    assert r'''X-Note: it''s \"ready\"''' in text
    assert result.ok is (code == 0) and result.exit_code == code
    assert result.output == reply
