"""Windows variants of Odin's tool functions (phase 3: execution on this computer).

Each replaces one function routed by ``@windows_variant`` and is the Linux body
with only its POSIX steps replaced: commands run under Windows PowerShell in a
job (``windows_exec``), ``read_file`` and ``apply_patch`` reach this computer
without a POSIX shell (``windows_read``, ``windows_patch``), background jobs are
job objects (``windows_jobs``), and this computer is a Windows host.
``tests/test_desktop_platform_variants.py`` pins each Linux original, so a
change there forces a review here.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from ...tools.ssh import is_local_address
from ...tools.windows_host import runs_windows
from .windows_exec import (
    default_interpreter,
    interpreters_for,
    local_host_test,
    run_local_command,
    run_local_script,
    supported_host_os,
    unsupported_interpreter,
)
from .windows_helpers import probe
from .windows_jobs import WindowsProcessRegistry, create_job_shell
from .windows_patch import apply_on_host
from .windows_read import is_absolute, read_on_host
from .windows_remote import run_ssh_command as remote_ssh
from .windows_ssh import known_hosts_option
from .windows_validate import POWERSHELL_START, VALIDATION_HOSTS

if TYPE_CHECKING:
    from pathlib import Path

    from ...health.startup import DiagnosticResult
    from ...tools.hosts import HostLease
    from ...tools.hosts.control import HostCandidate


def _remote(self, alias):
    resolved = self._resolve_host(alias) if alias else None
    return resolved is not None and not is_local_address(resolved[0])


async def handle_read_file(self, inp: dict) -> str | tuple[str, int]:
    if _remote(self, inp.get("host")):
        from ...tools.handlers.files_docs import FilesDocsTools

        handler = FilesDocsTools._handle_read_file
        return await getattr(handler, "linux_original", handler)(self, inp)

    from src.tools.handlers.files_docs import (
        _READ_FILE_BODY_MAX_CHARS,
        _READ_FILE_RAW_BODY_MAX_BYTES,
        _READ_FILE_RESULT_MAX_CHARS,
        _drop_known_awk_warnings,
        base64,
        binascii,
        json,
        scrub_output_secrets,
    )
    path = inp.get("path")
    host = inp.get("host")
    if not path:
        return "Error: 'path' is required for read_file."
    if not isinstance(path, str) or not is_absolute(path):
        return f"Error: read_file requires an absolute path, got {path!r}."
    if not host:
        return "Error: 'host' is required for read_file."

    raw_lines = inp.get("lines", 200)
    # Validate here as well as in the JSON schema: skills and internal
    # callers can invoke handlers without schema validation.
    if type(raw_lines) is not int or raw_lines <= 0:  # bool is not a count
        return "Error: 'lines' must be a positive integer count (maximum 1000)."
    if raw_lines > 1000:
        return "Error: 'lines' must not exceed 1000."
    lines = raw_lines

    raw_start = inp.get("start_line", 1)
    if type(raw_start) is not int or raw_start <= 0:  # bool is not a line number
        return "Error: 'start_line' must be a positive one-based integer."
    if raw_start > 2**53 - 1:
        return "Error: 'start_line' must not exceed 9007199254740991."
    start_line = raw_start

    raw_mode = inp.get("raw", False)
    if type(raw_mode) is not bool:
        return "Error: 'raw' must be a boolean."

    from src.tools.output_delivery import get_delivery_budget

    result_budget = min(_READ_FILE_RESULT_MAX_CHARS, get_delivery_budget(self.config))
    # Reserve the complete framing at the source. The default allocations
    # remain unchanged; smaller configured delivery caps return fewer whole
    # source lines, never a downstream splice through content or metadata.
    numbered_budget = min(_READ_FILE_BODY_MAX_CHARS, result_budget - 256)
    raw_budget = min(_READ_FILE_RAW_BODY_MAX_BYTES, result_budget - 600)

    raw = await read_on_host(
        self, host, path=path, start=start_line,
        count=lines, budget=raw_budget if raw_mode else numbered_budget, raw_mode=raw_mode)
    is_tuple = isinstance(raw, tuple)
    if is_tuple:
        text, code = str(raw[0]), int(raw[1])
    else:
        text, code = str(raw), None
    if not raw_mode:
        text = _drop_known_awk_warnings(text)

    if raw_mode and (code == 0 or code is None):
        # The envelope is the end of the output. Without connection reuse
        # every command logs in by itself, and what ssh prints then (a
        # login banner, a warning) comes before it.
        before, _, last_line = text.rstrip("\n").rpartition("\n")
        if last_line.startswith("ERROR\t"):
            try:
                oversize_line = int(last_line.split("\t", 1)[1])
            except ValueError:
                return "Error: read_file raw transport returned an invalid envelope.", 1
            return (
                f"Error: source line {oversize_line} exceeds the read_file "
                "output budget; no lines returned.",
                1,
            )
        try:
            encoded = before.rpartition("\n")[2]
            fields = last_line.split("\t")
            if len(fields) != 7 or fields[0] != "ODIN_READ_FILE_RAW_META_V1":
                raise ValueError("missing raw metadata")
            requested_start = int(fields[1])
            requested_lines = int(fields[2])
            returned_start = None if fields[3] == "-" else int(fields[3])
            returned_end = None if fields[4] == "-" else int(fields[4])
            continuation = None if fields[5] == "-" else int(fields[5])
            content_bytes = int(fields[6])
            content = base64.b64decode(encoded, validate=True)
            if len(content) != content_bytes:
                raise ValueError("raw content length mismatch")
            # Raw transport must not bypass the standard secret-output
            # boundary merely because its internal bytes are base64 encoded.
            # Raw mode is a UTF-8 text contract; reject other encodings and
            # redact recognized textual secrets before framing the public
            # model-facing content.
            source_text = content.decode("utf-8", errors="strict")
            scrubbed_text = scrub_output_secrets(source_text)
            scrubbed_content = scrubbed_text.encode("utf-8")
            content_bytes = len(scrubbed_content)
        except UnicodeDecodeError:
            return "Error: read_file raw mode requires UTF-8 text content.", 1
        except (ValueError, TypeError, binascii.Error):
            return "Error: read_file raw transport returned an invalid envelope.", 1
        metadata = {
            "requested_start_line": requested_start,
            "requested_lines": requested_lines,
            "returned_start_line": returned_start,
            "returned_end_line": returned_end,
            "truncated": continuation is not None,
            "continue_at_start_line": continuation,
            "content_encoding": "utf-8",
            "content_bytes": content_bytes,
            "content_redacted": scrubbed_text != source_text,
        }
        header = json.dumps(metadata, ensure_ascii=True, separators=(",", ":"))
        text = (
            f"<<<ODIN_READ_FILE_RAW_V1 {header}>>>\n"
            "<<<ODIN_READ_FILE_RAW_CONTENT_V1>>>\n"
            f"{scrubbed_text}"
            "<<<ODIN_READ_FILE_RAW_END_V1>>>"
        )

    # The generic transport's defensive 16K truncator keeps head+tail.
    # Never infer transport truncation from payload content: a source file
    # may legitimately contain the transport marker literal. The source
    # program is already bounded below this threshold, so only the actual
    # returned length is a trustworthy overrun signal here.
    if len(text) > result_budget:
        return "Error: read_file envelope exceeds the delivery budget; no lines returned.", 1
    # The source-budget guard is a handler failure even though awk itself
    # completed normally. Preserve a typed nonzero result through the
    # executor rather than letting an "Error:" string ride exit code 0.
    if code == 0 and text.startswith("Error: source line "):
        return text, 1
    if is_tuple:
        assert code is not None
        return text, code
    return text


# Lifted from the Linux original.
def check_host_inventory_compat(tools_config: Any) -> DiagnosticResult:
    """Warn about legacy host shapes without turning an upgrade into an outage."""
    from src.health.startup import DiagnosticResult, re  # noqa: I001
    hosts = getattr(tools_config, "hosts", {})
    if not hosts:
        return DiagnosticResult(
            name="host_inventory_compat",
            passed=True,
            detail="No managed hosts configured — skipped",
        )
    alias_pattern = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
    issues: list[str] = []
    for alias, host in hosts.items():
        if not alias_pattern.fullmatch(alias):
            issues.append(f"tools.hosts alias {alias!r} is not editable in the Hosts panel")
        if getattr(host, "os", "linux") not in supported_host_os(getattr(host, "address", "")):
            issues.append(
                f"tools.hosts.{alias}.os={getattr(host, 'os', '')!r} is legacy-only"
            )
        if (
            getattr(host, "trust_mode", "legacy") in {"pinned", "tofu", "ca"}
            and not getattr(host, "host_keys", [])
        ):
            issues.append(f"tools.hosts.{alias} has no usable pinned host key")
    configured = set(hosts)
    dangling = set(
        getattr(getattr(tools_config, "governor", None), "host_overrides", {})
    ) - configured
    if dangling:
        issues.append(
            "tools.governor.host_overrides names unknown hosts: "
            + ", ".join(sorted(dangling))
        )
    default_host = getattr(tools_config, "default_host", "")
    if default_host and default_host not in configured:
        issues.append(f"tools.default_host names unknown host {default_host!r}")
    if issues:
        return DiagnosticResult(
            name="host_inventory_compat",
            passed=False,
            detail="; ".join(issues),
            recommendation=(
                "Existing entries remain loaded. Normalize them through config.yml or the "
                "Hosts and Host Access panels before relying on omitted-host execution."
            ),
            metadata={"issue_count": len(issues)},
        )
    return DiagnosticResult(
        name="host_inventory_compat",
        passed=True,
        detail="Managed-host inventory and explicit defaults are coherent",
        metadata={"host_count": len(hosts)},
    )


# Lifted from the Linux original.
def validate_host_details(alias: Any, body: Mapping[str, Any]) -> dict[str, Any]:
    from ...tools.hosts.control import validate_host_details as validate

    if not is_local_address(str(body.get("address", "")).strip()):
        return getattr(validate, "linux_original", validate)(alias, body)
    # Keep the local account spellings accepted by the Windows app before SSH PCs.
    from src.tools.hosts.control import HostTrustError, _ALIAS_RE, _HOSTNAME_RE, _USER_RE, _clean_line, ipaddress, scrub_output_secrets  # noqa: E501, I001
    name = _clean_line(alias, "alias", 64, required=True)
    if not _ALIAS_RE.fullmatch(name) or name.startswith("-"):
        raise HostTrustError("alias must start with a letter and use letters, digits, . _ or -")
    address = _clean_line(body.get("address", ""), "address", 253, required=True)
    if address.startswith("-") or any(char in address for char in "[]/@ "):
        raise HostTrustError("address is not a plain hostname or IP address")
    try:
        ipaddress.ip_address(address)
    except ValueError:
        if not _HOSTNAME_RE.fullmatch(address):
            raise HostTrustError("address is not a valid hostname or IP address")
    ssh_user = _clean_line(body.get("ssh_user", "root"), "ssh_user", 64, required=True)
    if not _USER_RE.fullmatch(ssh_user) or ssh_user.startswith("-"):
        raise HostTrustError("ssh_user is invalid")
    host_os = _clean_line(body.get("os", "linux"), "os", 16, required=True).lower()
    if host_os not in supported_host_os(address):
        raise HostTrustError("os must be 'linux', 'macos' or 'windows'")
    port = body.get("port", 22)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise HostTrustError("port must be an integer between 1 and 65535")
    description = _clean_line(body.get("description", ""), "description", 200)
    description = scrub_output_secrets(description)
    trust_mode = _clean_line(body.get("trust_mode", "pinned"), "trust_mode", 16).lower()
    if trust_mode not in {"legacy", "pinned", "ca", "tofu"}:
        raise HostTrustError("trust_mode must be legacy, pinned, ca, or tofu")
    return {
        "alias": name,
        "address": address,
        "ssh_user": ssh_user,
        "os": host_os,
        "port": port,
        "description": description,
        "enabled": bool(body.get("enabled", True)),
        "trust_mode": trust_mode,
    }


# Lifted from the Linux original (HostEnrollmentManager._test).
async def host_test(self, candidate: HostCandidate) -> HostCandidate:
    return await self._test_platform(
        candidate, local_test=local_host_test, trust_option=known_hosts_option,
    )


# Lifted from the Linux original.
async def handle_run_script(self, inp: dict) -> str | tuple[str, int]:
    """Write a script to a temp file, execute it, and clean up."""
    from src.tools.handlers.system import ToolFailure, _truncate_lines, is_test_command, is_test_failure  # noqa: E501, I001
    from src.tools.input_defaults import default_if_empty

    from .windows_exec import SCRIPT_EXTENSIONS
    host = inp.get("host")
    script = inp.get("script")
    if not host:
        host = self._resolve_default_host(self._current_user_id)
        if not host:
            return "Error: 'host' is required for run_script."
    if not script:
        return "Error: 'script' is required for run_script."
    resolved = self._resolve_host(host)
    if not resolved:
        return f"Unknown or disallowed host: {host}"
    address, ssh_user, _os = resolved
    if not is_local_address(address):
        from ...tools.handlers.system import SystemTools

        handler = SystemTools._handle_run_script
        return await getattr(handler, "linux_original", handler)(self, {**inp, "host": host})
    interpreter = default_if_empty(inp.get("interpreter"), default_interpreter(self, host))
    kind = "command" if interpreter == "powershell" else "script"
    allowed, denial, governor_note = self._govern_command(script, host, kind=kind)
    if not allowed:
        return denial

    # Sanitize interpreter to prevent injection
    allowed_interpreters = interpreters_for(self, host)
    if interpreter not in allowed_interpreters:
        return ToolFailure(
            f"{unsupported_interpreter(interpreter, allowed_interpreters)} "
            f"Use one of: {', '.join(sorted(allowed_interpreters))}"
        )

    filename = inp.get("filename") or f"odin_script{SCRIPT_EXTENSIONS[interpreter]}"

    # Stream output if enabled for this tool
    on_output = None
    finish_cb = None
    if self.output_streamer and self.output_streamer.is_enabled("run_script"):
        _, on_output, finish_cb = self.output_streamer.create_callback(
            "run_script",
            channel_id=host,
        )

    code, output = await run_local_script(
        self, address, ssh_user, interpreter, script, filename, on_output)
    if finish_cb:
        try:
            await finish_cb()
        except Exception:
            pass
    if code != 0:
        result = f"Script failed (exit {code}):\n{_truncate_lines(output)}"
        if (
            self._branch_freshness_enabled
            and is_test_command(script)
            and is_test_failure(result)
        ):
            result = await self._annotate_with_freshness(
                result, host, "run_script", script
            )
        text = f"{governor_note}{result}" if governor_note else result
        return text, code
    output = _truncate_lines(output)
    text = f"{governor_note}{output}" if governor_note else output
    return text, 0


# Lifted from the Linux original.
async def start_local_reserved(
    self, host: str, command: str, timeout: int = 300, *, owner_id: str | None = None,
    host_alias: str = "", host_identity: str = "", origin_channel: str = "",
    scope_id: str = "", host_binding: dict | None = None, host_lease: HostLease | None = None,
    origin=None, agent_start=None,
) -> str:
    """Start a background process locally. Returns confirmation with PID.

    ``host_lease`` is the generation-bound admission evidence the handler
    already acquired for this start (H2). It is held for the job's WHOLE
    lifetime — admission evidence while it runs, plus the live lease
    reference that lets ``force_revoke_host``/``shutdown`` see and fence
    this exact generation — and released only when the job settles or is
    torn down. Never persisted.
    """
    from src.tools.process_manager import JOB_TOKEN_ENV, MAX_LIFETIME_SECONDS, Path, ProcessInfo, WorkspaceError, asyncio, command_display, log, os, safe_text, secrets, time, workspace_env  # noqa: E501, I001
    from src.tools.ssh import is_local_address

    if not is_local_address(host):
        return self._refuse_start(
            host_lease, "Error: remote process start requires a generation-bound host lease.",
        )

    alias = host_alias or host
    if alias in self._revoking_aliases or (host_lease is not None and host_lease.revoked):
        return self._refuse_start(host_lease, "Error: host force-revoked; process not started.")
    revoke_epoch = self._local_revoke_epochs.get(alias, 0)

    try:
        # start_new_session puts the shell at the head of its own process
        # group, so kill()/shutdown() can take out descendants
        # (`sh -c 'x & ...'`) instead of just the shell leader.
        workspace = self._resolve_workspace()
        job_token = secrets.token_hex(8)
        env = dict(workspace_env(Path(workspace))) if workspace else dict(os.environ)
        env[JOB_TOKEN_ENV] = job_token
    except WorkspaceError as e:
        # The workspace is unusable. This is a REFUSAL, not a spawn error:
        # it must read as a failure to the tool loop, not as a started
        # process (PR #239 round-4 — the plain string was classified ok).
        return self._refuse_start(
            host_lease, f"Error: cannot start background process — {e}"
        )
    try:
        from src.tools.command_shell import ShellUnavailableError, resolve_local_shell

        mode = self._command_shell() if callable(self._command_shell) else self._command_shell
        shell_choice = resolve_local_shell(mode)
        proc = await create_job_shell(  # Windows: PowerShell in a job of its own
            command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            stdin=asyncio.subprocess.PIPE,
            start_new_session=True,
            cwd=workspace,
            env=env,
            shell_choice=shell_choice,
        )
    except ShellUnavailableError as exc:
        return self._refuse_start(host_lease, f"Error: {exc}")
    except asyncio.CancelledError:
        # Cancellation is not a refusal, but it is still an exit path: the
        # generation reference must be processed before it propagates, or
        # a cancelled start leaks a lease for a job that never existed.
        self._release_start_lease(host_lease)
        raise
    except Exception as e:
        return self._refuse_start(host_lease, f"Failed to start process: {e}")

    pid = proc.pid
    info = ProcessInfo(
        pid=pid,
        command=command,
        host=host,
        start_time=time.time(),
        process=proc,
        effective_shell=shell_choice.name,
        shell_executable=shell_choice.executable,
        job_token=job_token,
        owner_id=owner_id,
        host_alias=host_alias,
        host_identity=host_identity,
        origin_channel=origin_channel,
        scope_id=scope_id,
        host_binding=host_binding,
        host_lease=host_lease,
        origin_agent_id=origin.agent_id if origin else "",
        origin_root_id=origin.root_id if origin else "",
    )
    self._processes[pid] = info
    self._retained_generations[info.generation] = info
    if agent_start is not None:
        agent_start.generation = info.generation
    self._own_children.add(pid)

    # Drainage and terminal-state publication are SEPARATE tasks:
    # the reader drains stdout; the watcher publishes status at
    # leader exit and reaps the group (which closes the pipe).
    try:
        info._reader_task = asyncio.create_task(self._read_output(info))
        info._exit_task = asyncio.create_task(self._watch_exit(info))
        from src.async_utils import fire_and_forget

        info._lifetime_task = fire_and_forget(
            self._enforce_lifetime(info, MAX_LIFETIME_SECONDS), name=f"process_lifetime:{pid}"
        )
        self._persist_output(info)
    except BaseException:
        # The job is already spawned and recorded, so it now OWNS the
        # lease. Tear the process down instead of leaving an untracked
        # generation reference behind (H2); an unstartable lifecycle
        # deliberately fails loud here.
        await self._terminate_bound_host_job(info)
        raise

    if (revoke_epoch != self._local_revoke_epochs.get(alias, 0)
            or alias in self._revoking_aliases
            or (host_lease is not None and host_lease.revoked)):
        # Spawn crossed the revoke snapshot. Install the complete lifecycle
        # before teardown: even an unprovable kill must not strand a
        # permanently-running record or its concurrency slot.
        gone = await self._terminate_bound_host_job(info)
        if not gone:
            info.status = "unknown"
            info.finished_at = info.finished_at or time.time()
            info.capture_error = info.capture_error or "process cleanup could not be confirmed"
            self._persist_output(info)
        return ("Error: host force-revoked; process terminated."
                if gone else
                "Error: host force-revoked; process outcome unknown outcome_unknown=true.")

    if self._unclaimed(origin, agent_start):
        # The agent was killed, or its invocation cancelled, while this
        # start settled. The record keeps its lease unless cleanup is proven.
        gone = await self._terminate_bound_host_job(info)
        if not gone:
            info.status = "unknown"
            info.finished_at = info.finished_at or time.time()
            info.capture_error = info.capture_error or "process cleanup could not be confirmed"
            self._persist_output(info)
        if agent_start is not None:
            agent_start.outcome = "stopped" if gone else "unknown"
        return ("Error: the agent that started this job was stopped while it started; "
                "process terminated." if gone else
                "Error: the agent that started this job was stopped while it started; "
                "process outcome unknown outcome_unknown=true.")

    log.info("Started process PID %d: %s", pid, command_display(command))
    return f"Process started (PID {pid}): {safe_text(command)}"


# Lifted from the Linux original.
def ensure_process_registry(self):
    """Lazy-init the ProcessRegistry ON THE EXECUTOR (RFC-004 P4).

    The attribute stays here — not on the system domain — because the
    web API (agents_loops, config_admin) and graceful shutdown read
    ``tool_executor._process_registry`` directly.
    """
    if not hasattr(self, "_process_registry"):
        # Pass the RESOLVER, not a resolved string: each background spawn
        # must re-verify the workspace's mutable filesystem invariants.
        self._process_registry = WindowsProcessRegistry(  # Windows: jobs, not sessions
            workspace=self._ensure_local_workspace,
            remote_exec=self._exec_remote_target,
            remote_exec_once=self._exec_remote_target_once,
            retention_dir=self._retention_root() / "process-output",
            acquire_output_lease=self._acquire_process_cleanup_lease,
            command_shell=lambda: self._command_shell_mode(),
        )
    return self._process_registry


# Lifted from the Linux original.
async def handle_apply_patch(self, inp: dict) -> str | tuple[str, int]:
    import json
    import shlex

    from ...tools.handlers.files_docs import FilesDocsTools

    if _remote(self, inp.get("host")):
        handler = FilesDocsTools._handle_apply_patch
        return await getattr(handler, "linux_original", handler)(self, inp)

    host = inp.get("host")
    root = inp.get("root")
    patch_text = inp.get("patch_text")
    if not host:
        return "Error: 'host' is required for apply_patch.", 1
    if not isinstance(root, str) or not is_absolute(root):
        return "Error: 'root' must be an absolute path for apply_patch.", 1
    if not isinstance(patch_text, str):
        return "Error: 'patch_text' is required for apply_patch.", 1

    from src.tools.apply_patch import PatchError, parse_patch

    try:
        plan = parse_patch(patch_text)
    except PatchError as exc:
        return f"Error: invalid apply_patch envelope: {exc}", 1

    resolved = self._resolve_host(host)
    if not resolved:
        return f"Unknown or disallowed host: {host}", 1

    # Only the representative write command goes through the governor. The child
    # receives the actual plan on stdin, never as shell syntax.
    allowed, denial, _ = self._govern_command(f"apply_patch --root {shlex.quote(root)}", host)
    if not allowed:
        return denial, 1

    plan_json = json.dumps(plan, ensure_ascii=True, separators=(",", ":"))
    return FilesDocsTools._patch_result(
        await apply_on_host(self, host, root=root, plan_json=plan_json)
    )


# Lifted from the Linux original.
async def exec_command(
    self,
    address: str,
    command: str,
    ssh_user: str = "root",
    timeout: int | None = None,
    on_output=None,
    use_workspace: bool = False,
    target=None,
    use_command_shell: bool = False,
    max_ssh_attempts: int | None = None,
    ssh_multiplex: bool = True,
    end_with_channel: bool = False,
    machine_reply: bool = False,
) -> tuple[int, str]:
    """Execute a command locally or via SSH depending on host address.

    Local hosts (127.0.0.1, localhost, ::1) use direct subprocess —
    no SSH key needed, no network overhead.

    Both paths are wrapped in bulkhead semaphores so that a flood of
    SSH commands cannot exhaust subprocess/FD resources needed by
    local commands (and vice versa).

    When *on_output* is provided, stdout lines are streamed to the
    callback as they arrive (in addition to being collected).

    Internal/code-built commands always use /bin/sh. Only raw public
    command routes explicitly opt into tools.command_shell; workspace
    selection is independent (run_script uses a workspace but not this).

    ``end_with_channel`` is set only by user foreground commands (the
    command tools and validate_action probes), independently of the
    workspace and shell choices: on a remote host the command then ends
    when its SSH channel closes (see run_ssh_command). Local commands
    already end with their supervisor.
    """
    from src.tools.executor import BulkheadFullError, CommandUnavailable, _current_tool_timeout_ctx, _host_lease_ctx, is_local_address  # noqa: E501, I001
    if timeout is None:
        timeout = _current_tool_timeout_ctx.get() or self.config.command_timeout_seconds
    active_lease = _host_lease_ctx.get()
    if target is None and active_lease is not None:
        candidate = active_lease.target
        if candidate.address == address and candidate.ssh_user == ssh_user:
            target = candidate
    if is_local_address(address):
        # The workspace applies ONLY to raw user commands, and only because
        # the caller asked for it. This primitive also backs apply_patch,
        # PDF host reads, and validation probes, whose fixed-path behavior
        # must remain independent of the raw-command workspace. Default
        # False preserves that separation.
        cwd = self._ensure_local_workspace() if use_workspace else None
        bh = self.bulkheads.get("subprocess")
        if bh:
            try:
                async with bh.acquire():
                    return await run_local_command(
                        command,
                        timeout=timeout,
                        on_output=on_output,
                        cwd=cwd,
                        command_shell=self._command_shell_mode() if use_command_shell else "sh",
                    )
            except BulkheadFullError:
                return 1, CommandUnavailable(
                    "Error: subprocess bulkhead full — too many concurrent local commands"
                )
        return await run_local_command(
            command, timeout=timeout, on_output=on_output, cwd=cwd,
            command_shell=self._command_shell_mode() if use_command_shell else "sh",
        )
    if runs_windows(target):
        # Windows OpenSSH has no ControlMaster, even for PC-to-PC calls.
        return await self._exec_on_windows(
            target, command, timeout, on_output, max_ssh_attempts, False,
        )
    ssh_retry = self.config.ssh_retry
    if target is not None:
        address = target.address
        ssh_user = target.ssh_user
    ssh_kwargs: dict[str, Any] = dict(
        host=address,
        command=command,
        ssh_key_path=target.key_path if target is not None else self.config.ssh_key_path,
        known_hosts_path=(
            target.known_hosts_path
            if target is not None
            else self.config.ssh_known_hosts_path
        ),
        timeout=timeout,
        ssh_user=ssh_user,
        port=target.port if target is not None else 22,
        host_key_alias=target.host_key_alias if target is not None else "",
        target_id=target.runtime_key if target is not None else "",
        max_retries=ssh_retry.max_retries if max_ssh_attempts is None else max_ssh_attempts,
        retry_base_delay=ssh_retry.base_delay,
        retry_max_delay=ssh_retry.max_delay,
        pool=None,  # Windows' OpenSSH has no ControlMaster, so a start is never multiplexed
        on_output=on_output,
        multiplex=ssh_multiplex,
    )
    if end_with_channel:
        ssh_kwargs["end_with_channel"] = True
    if machine_reply:
        ssh_kwargs["machine_reply"] = True
    bh = self.bulkheads.get("ssh")
    if bh:
        try:
            async with bh.acquire():
                return await remote_ssh(**ssh_kwargs)
        except BulkheadFullError:
            return 1, CommandUnavailable(
                "Error: SSH bulkhead full — too many concurrent SSH commands"
            )
    return await remote_ssh(**ssh_kwargs)


# Lifted from the Linux original.
def pdf_lock_path() -> Path:
    from src.runtime.pdf_resources import Path, __file__, sys  # noqa: I001
    prefix = Path(sys.prefix).resolve()
    if prefix.name == "python" and prefix.parent.name == "runtime":
        return prefix.parent / "pdf.lock.json"
    # The packaged Windows runtime ships its own lock under the plain name.
    return Path(__file__).resolve().parents[2] / "app/packaging/python/pdf.lock.win_amd64.json"


# Lifted from the Linux original.
def read_pdf_lock() -> dict:
    from src.runtime.pdf_resources import PdfUnavailable, _lock_path, json  # noqa: I001
    try:
        lock = json.loads(_lock_path().read_text(encoding="utf-8"))
        digest = lock["sha256"]
        if (lock["schema"] != 1 or lock["package"] != "PyMuPDF"
                or lock["platform"] != "windows-amd64"
                or not isinstance(digest, str) or len(digest) != 64
                or any(c not in "0123456789abcdef" for c in digest)
                or not lock["url"].startswith("https://")
                or not lock["wheel"].endswith(".whl")):
            raise ValueError("invalid pinned wheel")
        import platform

        if platform.machine() != "AMD64":
            raise PdfUnavailable("PDF support download is only available for x64 Windows.")
        return lock
    except PdfUnavailable:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise PdfUnavailable(
            "PDF support download cannot start: the pinned wheel lock is missing or invalid."
        ) from exc


# Lifted from the Linux original.
async def handle_http_probe(self, inp: dict) -> str | tuple[str, int]:
    from src.dns import run_dns
    from src.tools.handlers.browser_web import _truncate_lines
    from src.tools.http_probe_ops import build_http_probe_command, normalize_probe_headers
    from src.tools.windows_host.calls import curl_text

    try:
        # Decode strict wire headers before host authorization and retain
        # the canonical dict for the existing execution interface.
        if "headers" in inp:
            inp = {**inp, "headers": normalize_probe_headers(inp["headers"])}
    except ValueError as e:
        return f"http_probe error: {e}", 1

    # Validate before acquiring a generation lease: refused construction
    # has no transport and must not pin the host generation.
    try:
        cmd = await run_dns(build_http_probe_command, inp)
    except ValueError as e:
        return f"http_probe error: {e}", 1

    host = inp.get("host", "")
    if host:
        lease = self._acquire_host(host)
        if not lease:
            return f"Unknown or disallowed host: {host}"
        target = lease.target
        address, ssh_user = target.address, target.ssh_user
        if runs_windows(target):
            cmd = curl_text(cmd)
    else:
        lease = None
        target = None
        address = "127.0.0.1"
        ssh_user = "root"

    if lease is not None:
        with lease:
            code, output = await lease.run(
                lambda: probe(self, address, cmd, ssh_user, target=target)
            )
    else:
        code, output = await probe(self, address, cmd, ssh_user)
    # curl's exit code is the ground truth and was being discarded: a
    # connection failure (exit 7, status_code 000) returned prose that
    # matched no error prefix, so the executor classified the probe as a
    # SUCCESS and the audit log recorded it approved with no error
    # (adversarial review, reproduced). Structured returns make the status
    # a fact rather than an inference.
    if code != 0 and not output.strip():
        return f"http_probe failed (exit {code}): curl returned no output", code
    if not output.strip():
        return "http_probe: no response received", 1
    return _truncate_lines(output), code


# Lifted from the Linux original.
async def handle_validate_action(self, inp: dict) -> str:
    from src.tools.executor import _host_lease_ctx
    from src.tools.handlers.validation import (
        ContextVar,
        Iterator,
        contextmanager,
        log,
    )
    from src.tools.post_validation import (
        format_report_summary,
        report_as_json,
        run_bundle,
    )

    raw_checks = inp.get("checks")
    if not isinstance(raw_checks, list) or not raw_checks:
        return (
            "Error: 'checks' must be a non-empty list. See tool description for check schema."
        )

    bundle_name = str(inp.get("bundle_name") or "unnamed").strip()[:120]
    default_host = inp.get("default_host")
    default_host = str(default_host).strip() if default_host else None
    if not default_host:
        default_host = self._resolve_default_host(self._current_user_id) or None
    grace_seconds = int(inp.get("grace_seconds") or 0)
    grace_seconds = max(0, min(grace_seconds, 60))
    max_parallel = int(inp.get("max_parallel") or 12)
    fmt = str(inp.get("format") or "summary").strip().lower()

    governor = getattr(self, "command_governor", None)
    active_lease: ContextVar[HostLease | None] = ContextVar(
        "validation_host_lease", default=None,
    )

    @contextmanager
    def _bind_host(alias: str) -> Iterator[tuple[str, str, str] | None]:
        # Pin before building the OS-specific command. Acquiring after the
        # governor could execute an old-OS probe on a newly published host.
        lease = self._acquire_host(alias)
        if lease is None:
            yield None
            return
        with lease:
            token = active_lease.set(lease)
            target_token = _host_lease_ctx.set(lease)
            try:
                yield alias, "", lease.target.os
            finally:
                _host_lease_ctx.reset(target_token)
                active_lease.reset(token)

    async def _exec(
        _address: str,
        command: str,
        _ssh_user: str,
        *,
        timeout: int,
        use_workspace: bool = False,
        use_command_shell: bool = False,
    ) -> tuple[int, str]:
        lease = active_lease.get()
        if lease is None or lease.target.alias != _address:
            raise PermissionError(f"unbound validation host alias: {_address}")
        # Never mutate shared state here — concurrent checks would race.
        # _exec_command accepts a per-call timeout, which is honored
        # directly by the SSH/local primitives without touching self.
        if governor is not None:
            try:
                # Use the shared run_command admission path: it carries
                # the task-local requester tier and exact effective alias.
                allowed, denial, _note = self._govern_command(command, _address)
            except Exception as ge:
                # Fail-closed on governor exceptions: we advertise
                # command-type checks as going through the governor;
                # silently bypassing it if the governor blows up would
                # be exactly the "safe unless error path" foot-gun
                # Odin flagged. Emit the error into the result so the
                # operator sees it, and treat the check as errored.
                log.exception("governor check raised for validation command")
                raise RuntimeError(
                    f"validate_action: governor check raised {type(ge).__name__}: {ge}"
                ) from ge
            if not allowed:
                raise PermissionError(f"governor-blocked: {denial}")
        # Forwarded per check from run_bundle: True only for type=command
        # (user-supplied text, a raw command route like run_command —
        # round 10); fixed-shape probes must keep pre-PR cwd semantics so
        # an unusable workspace cannot disable service/process/http/port
        # validation (round 11).
        # _bind_host returns the alias for governor admission, while this
        # task-local lease supplies BOTH metadata and exact transport target.
        # wait_for's child task inherits the context, never a shared alias map.
        # Every probe is a bounded foreground command: on a remote host it
        # ends when its channel closes (a timeout, a cancelled check),
        # whatever its workspace and shell choices.
        target = lease.target
        local = is_local_address(target.address)
        # Windows: PowerShell's own start is not part of the check's limit. The address and port
        # probes end by themselves at that limit, with their answer (a closed port takes 2 s to
        # refuse); the service, process and log ones have no limit but this.
        limit = timeout + POWERSHELL_START if local and not use_command_shell else timeout
        return await lease.run(
            lambda: self._exec_command(
                target.address,
                command,
                target.ssh_user,
                timeout=limit,
                use_workspace=use_workspace,
                target=target,
                use_command_shell=use_command_shell or local,
                end_with_channel=True,
                machine_reply=True,
            )
        )

    # Windows: checks aimed at this computer get Windows probes (windows_validate).
    def local_alias(alias):
        lease = active_lease.get()
        return bool(lease and lease.target.alias == alias
                    and is_local_address(lease.target.address))

    hosts = VALIDATION_HOSTS.set((local_alias, default_host))
    try:
        report = await run_bundle(
            raw_checks,
            bundle_name=bundle_name,
            default_host=default_host,
            resolve_host=self._resolve_host,
            bind_host=_bind_host,
            exec_command=_exec,
            grace_seconds=grace_seconds,
            max_parallel=max_parallel,
        )
    finally:
        VALIDATION_HOSTS.reset(hosts)

    if fmt == "json":
        return report_as_json(report)
    return format_report_summary(report)
