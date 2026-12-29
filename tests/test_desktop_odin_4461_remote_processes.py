"""Odin #947: a reboot, not a failover. Desktop uses Work instead of the web API."""
from __future__ import annotations

import ast
import asyncio
import getpass
import json
import re
import shutil
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import pytest

from src.tools import process_manager
from src.tools.process_manager import ProcessRegistry
from src.tools.ssh import run_ssh_command
from tests.test_desktop_ssh_known_hosts_options import private_ssh_server as private_ssh_server
from tests.test_desktop_work import bound
from tests.test_desktop_work import work as work
from tests.test_remote_processes import _Lease, _reply, _start_token
from tests.test_remote_processes import no_lifetime_tasks as no_lifetime_tasks


async def _wait_for_record(path):
    async with asyncio.timeout(5):
        while not path.exists():
            await asyncio.sleep(0.02)
    return json.loads(path.read_text())


async def _finish_job(root):
    # Open both ends so teardown never blocks if a faulty kill already ran.
    with (root / "in").open("r+b", buffering=0) as fifo:
        fifo.write(b"finish\n")
    return await _wait_for_record(root / "exit.json")


@pytest.fixture
async def reboot_job(private_ssh_server, tmp_path, monkeypatch, no_lifetime_tasks):
    port, key, host_key = private_ssh_server
    trust = tmp_path / "known_hosts"
    trust.write_text(f"[127.0.0.1]:{port} {host_key}")
    boot = tmp_path / "boot_id"
    boot.write_text(f"{uuid4()}\n")
    machine = tmp_path / "machine-id"
    machine.write_text(uuid4().hex + "\n")
    for name in ("_REMOTE_SUPERVISOR", "_REMOTE_CONTROLLER"):
        source = getattr(process_manager, name)
        source = source.replace("/proc/sys/kernel/random/boot_id", str(boot))
        source = source.replace("/etc/machine-id", str(machine))
        monkeypatch.setattr(process_manager, name, source)
    monkeypatch.setattr(process_manager, "MAX_LIFETIME_SECONDS", 30)

    async def execute(_target, command, timeout):
        return await run_ssh_command(
            "127.0.0.1", command, str(key), str(trust), timeout, ssh_user=getpass.getuser(),
            port=port, max_retries=0, multiplex=False, machine_reply=True,
        )

    reg = ProcessRegistry(remote_exec=execute)
    lease = _Lease()
    command = 'echo before-reboot; read -r line; test "$line" = finish && exit 17; exit 23'
    started = await reg.start_remote(lease, command)
    assert "Process started" in started, started
    info = reg._processes[-1]
    root = Path(info.remote_dir)
    try:
        await _wait_for_record(root / "tail.json")
        yield reg, info, lease, boot, root
    finally:
        if root.exists():
            if not (root / "exit.json").exists():
                await _finish_job(root)
            shutil.rmtree(root)


@pytest.mark.parametrize("action", ["poll", "wait", "kill", "write", "lifetime"])
async def test_remote_reboot_with_surviving_folder(reboot_job, action):
    reg, info, lease, boot, root = reboot_job
    assert "before-reboot\n" in await reg.poll(-1)
    boot.write_text(f"{uuid4()}\n")
    if action == "lifetime":
        await reg._enforce_lifetime(info, 0)
        result = info.termination_reason
    elif action == "write":
        result = await reg.write(-1, "unexpected\n")
    elif action == "kill":
        result = await reg.kill(-1)
    else:
        result = await asyncio.wait_for(reg.poll(-1, wait_seconds=20 if action == "wait" else 0), 5)
        assert "status=failed" in result
    assert "remote machine was restarted" in result
    assert info.status == "failed" and "failed" in reg.list_all()
    assert info.session_confirmed_empty and not info.transport_unknown
    assert info.remote_lease is None and reg._active_count() == 0
    assert await reg.shutdown() == 0
    read = _Lease()
    page = json.loads(await reg.poll(-1, cursor=info.generation + ":0", output_lease=read))
    assert read.run_count == 1 and lease.release_count == 1
    assert page["status"] == "failed" and page["text"] == "before-reboot\n"
    # The still-matching PID stands in for a reused one. Neither a signal nor
    # an unexpected stdin write would let it take the normal finish path.
    assert (await _finish_job(root))["exit_code"] == 17


async def test_remote_failover_is_not_a_reboot(reboot_job):
    reg, info, lease, boot, root = reboot_job
    machine = boot.with_name("machine-id")
    original_machine, original_boot = machine.read_text(), boot.read_text()
    boot.write_text(str(uuid4()))
    machine.write_text(uuid4().hex)
    # B has no job folder. A's supervisor is still running.
    hidden = root.with_suffix(".hidden")
    root.rename(hidden)
    try:
        assert "status=unknown outcome_unknown=true" in await reg.poll(-1)
    finally:
        hidden.rename(root)
    # Even a shared folder is not proof of a restart or a safe target.
    assert "outcome_unknown=true" in await reg.write(-1, "unexpected\n")
    machine.unlink()
    assert "outcome_unknown=true" in await reg.kill(-1)
    assert info.status == "running" and lease.release_count == 0 and reg._active_count() == 1
    machine.write_text(original_machine)
    boot.write_text(original_boot)
    assert original_machine.strip() not in (root / "ready.json").read_text()
    assert "before-reboot" in await reg.poll(-1)
    assert (await _finish_job(root))["exit_code"] == 17


async def test_remote_exit_survives_missing_machine_id(reboot_job):
    reg, info, lease, boot, root = reboot_job
    record = await _finish_job(root)
    boot.write_text(str(uuid4()))
    boot.with_name("machine-id").unlink()
    result = await reg.poll(-1)
    assert "status=failed exit_code=17" in result and "before-reboot\n" in result
    assert lease.release_count == 1 and reg._active_count() == 0
    boot.with_name("machine-id").write_text(uuid4().hex)
    page = await reg.poll(-1, cursor=info.generation + ":0", output_lease=_Lease())
    assert json.loads(page)["text"] == "before-reboot\n"
    record["finished_at"] -= process_manager.OUTPUT_RETENTION_SECONDS + 1
    (root / "exit.json").write_text(json.dumps(record))
    info.finished_at = record["finished_at"]
    reg._acquire_output_lease = lambda _: _Lease()
    await reg._expire_output_at_deadline(info)
    assert not root.exists()


async def test_remote_reboot_deleted_folder_needs_positive_proof(reboot_job):
    reg, info, lease, boot, root = reboot_job
    assert "before-reboot\n" in await reg.poll(-1)
    await _finish_job(root)
    shutil.rmtree(root)
    for value in (boot.read_text(), "invalid", None):
        if value is None:
            boot.unlink()
        else:
            boot.write_text(value)
        assert "status=unknown outcome_unknown=true" in await reg.poll(-1)
        assert info.status == "running" and lease.release_count == 0 and reg._active_count() == 1
    boot.write_text(f"{uuid4()}\n")
    result = await reg.poll(-1)
    assert "status=failed" in result and "remote machine was restarted" in result
    assert "output is gone" in result and "before-reboot" not in result
    assert info.status == "failed" and not info.transport_unknown
    assert lease.release_count == 1 and reg._active_count() == 0


@pytest.mark.parametrize("action", ["poll", "write", "kill", "lifetime"])
async def test_remote_reboot_keeps_unpolled_real_exit(reboot_job, action):
    reg, info, lease, boot, root = reboot_job
    await _finish_job(root)
    boot.write_text(f"{uuid4()}\n")
    if action == "write":
        assert "process is not running" in await reg.write(-1, "late")
    elif action == "kill":
        result = await reg.kill(-1)
        assert "already exited" in result and "containment=process_group_only" in result
    elif action == "lifetime":
        await reg._enforce_lifetime(info, 0)
    result = await reg.poll(-1, output_lease=_Lease())
    assert "status=failed exit_code=17" in result and "before-reboot\n" in result
    assert info.retained_bytes == len(b"before-reboot\n") and info.exit_code == 17
    assert info.termination_reason == ("timeout" if action == "lifetime" else None)
    assert lease.release_count == 1


async def test_reboot_darwin_restored_evidence(tmp_path, monkeypatch, no_lifetime_tasks, work):
    service, message, _ = work
    boot = tmp_path / "boot"
    boot.write_text(str(uuid4()).upper() + "\n")
    sysctl = tmp_path / "sysctl"
    sysctl.write_text(f'#!/bin/sh\ntest "$*" = "-n kern.bootsessionuuid" && cat {boot}\n')
    sysctl.chmod(0o700)
    platform_uuid = str(uuid4()).upper()
    ioreg = tmp_path / "ioreg"
    ioreg.write_text(f'''#!/bin/sh
echo '    "IOPlatformUUID" = "{platform_uuid}"'
''')
    ioreg.chmod(0o700)
    for name in ("_REMOTE_SUPERVISOR", "_REMOTE_CONTROLLER"):
        source = getattr(process_manager, name)
        ast.parse(source, feature_version=(3, 9))
        source = source.replace('sys.platform', '"darwin"')
        source = source.replace('/usr/sbin/sysctl', str(sysctl))
        source = source.replace('/usr/sbin/ioreg', str(ioreg))
        monkeypatch.setattr(process_manager, name, source)

    async def execute(_target, command, timeout):
        result = await asyncio.to_thread(
            subprocess.run, command, shell=True, capture_output=True, text=True, timeout=timeout,
        )
        return result.returncode, result.stdout

    evidence = tmp_path / "evidence"
    reg = ProcessRegistry(remote_exec=execute, retention_dir=evidence)
    lease = _Lease()
    assert "Process started" in await reg.start_remote(
        lease, "printf retained", owner_id=message.owner_id, origin_channel=message.conversation_id,
    )
    root = Path(reg._processes[-1].remote_dir)
    try:
        service.processes = reg
        service.register("process", -1, message)
        await _wait_for_record(root / "exit.json")
        (root / "exit.json").unlink()
        manifest, = evidence.glob("*.json")
        record = json.loads(manifest.read_text())
        assert platform_uuid.lower() not in manifest.read_text().lower()
        assert "remote_machine_digest" not in record and "remote_boot_id" not in record
        assert re.fullmatch(r"boot:[0-9a-f-]{36}:[0-9a-f]{64}", record["remote_start_id"])
        restored = ProcessRegistry(remote_exec=execute, retention_dir=evidence)
        service.processes = restored
        assert "read-only" in await restored.kill(-1)
        assert "status=unknown" in await restored.poll(-1, output_lease=_Lease())
        boot.write_text(f"{uuid4()}\n")
        preview = await restored.poll(-1, output_lease=_Lease())
        assert "status=failed" in preview and "retained" in preview
        entry, = service.list({"kind": "process"})["items"]
        assert entry["state"] == "failed" and entry["detail"]["exit_code"] is None
        assert entry["detail"]["termination_reason"] == "remote machine was restarted"
        assert entry["title"] == "printf retained" and not entry["actions"]
        assert await restored.shutdown() == 0
        again = ProcessRegistry(remote_exec=execute, retention_dir=evidence)
        boot.unlink()
        cursor = again._processes[-1].generation + ":0"
        page = await again.poll(-1, cursor=cursor, output_lease=_Lease())
        assert json.loads(page)["text"] == "retained"
        assert "not running" in await again.write(-1, "no")
        assert "already failed" in await again.kill(-1)
        info = again._processes[-1]
        expire = again._remote_controller_command(info, "expire")
        assert (await execute(None, expire, 5))[0] == 10
        info.finished_at = time.time() - process_manager.OUTPUT_RETENTION_SECONDS - 1
        again._acquire_output_lease = lambda _: _Lease()
        await again._expire_output_at_deadline(info)
        assert not root.exists() and info.output_revoked
    finally:
        if root.exists():
            shutil.rmtree(root)


async def test_reboot_racing_effects_and_partial_output(reboot_job):
    reg, info, lease, boot, root = reboot_job
    boot.write_text(f"{uuid4()}\n")
    (root / "out").unlink()
    preview, write, kill = await asyncio.gather(
        reg.poll(-1), reg.write(-1, "late"), reg.kill(-1),
    )
    assert "before-reboot" in preview and "capture incomplete" in preview
    assert "already failed" in write and "already failed" in kill
    assert lease.release_count == 1
    (root / "tail.json").unlink()
    assert "output is gone" in await reg.poll(-1, output_lease=_Lease())
    (root / "out").write_bytes(b"found again")
    assert "found again" in await reg.poll(-1, output_lease=_Lease())


async def test_reboot_work_stop_reports_failed_and_settled(reboot_job, work):
    reg, info, lease, boot, root = reboot_job
    service, message, context = work
    info.owner_id, info.origin_channel = message.owner_id, message.conversation_id
    service.processes = reg
    service.authorize_process = lambda item: item is info
    live = service.register("process", -1, message)
    assert live["state"] == "running" and live["actions"] == ["stop"]
    await _finish_job(root)
    shutil.rmtree(root)
    boot.write_text(f"{uuid4()}\n")
    receipt = await service.apply(bound(live, "stop"), owner_context=context)
    assert receipt["disposition"] == "done" and receipt["settlement"]["state"] == "settled"
    card, = service.list({"kind": "process"})["items"]
    assert card["state"] == "failed" and not card["actions"]
    assert card["detail"]["termination_reason"] == "remote machine was restarted"
    assert lease.release_count == 1 and "remote machine was restarted" in reg.list_all()
    result = await reg.poll(-1, offset=12, output_lease=_Lease())
    assert "output is gone" in json.loads(result)["capture_error"]


async def test_reboot_settles_unverified_group_at_lifetime_limit(reboot_job):
    reg, info, lease, boot, root = reboot_job
    record = await _finish_job(root)
    record.update(empty=False, group_empty=False)
    (root / "exit.json").write_text(json.dumps(record))
    assert "status=unknown" in await reg.poll(-1)
    assert not info.session_confirmed_empty and not lease.release_count
    boot.write_text(f"{uuid4()}\n")
    assert "status=unknown" in await reg.poll(-1)
    (root / "exit.json").unlink()
    await reg._enforce_lifetime(info, 0)
    assert info.session_confirmed_empty and lease.release_count == 1
    assert info.status == "failed" and info.exit_code == 17
    assert info.termination_reason is None
    (root / "exit.json").write_text(json.dumps(record))


async def test_reboot_rejects_incomplete_or_contradictory_evidence(no_lifetime_tasks):
    original = str(uuid4())

    async def execute(_target, command, timeout):
        if "nohup" in command:
            return _reply(token=_start_token(command), pid=101, pgid=101, sid=99,
                          start_id="77", boot_id=original, machine_digest="a" * 64)
        return code, json.dumps(reply)

    lease = _Lease()
    reg = ProcessRegistry(remote_exec=execute)
    await reg.start_remote(lease, "fixture")
    info = reg._processes[-1]
    proof = dict(ok=True, status="restarted", token=info.remote_token, boot_id=str(uuid4()),
                 machine_digest="a" * 64)
    for code, fields in [(1, {}), (0, {"boot_id": original.upper()}), (0, {"boot_id": None}),
                         (0, {"machine_digest": None}), (0, {"machine_digest": "b" * 64}),
                         (0, {"token": "another job"}), (0, {"unknown": True}),
                         (0, {"exit": {"exit_code": 0}}), (0, {"size": -1})]:
        reply = {**proof, **fields}
        for result in (await reg.poll(-1), await reg.kill(-1), await reg.write(-1, "x")):
            assert "outcome_unknown=true" in result
        assert info.status == "running" and info.exit_code is None and lease.release_count == 0
    reply = {**proof, "gone": True}
    assert await reg.shutdown() == 1
    assert info.status == "failed" and lease.release_count == 1
