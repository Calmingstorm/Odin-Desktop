"""Local command workspace: the 2026-07-27 wipe mechanism, closed.

The incident: an AE2 jar whose internal layout is ``data/`` was extracted and
then cleaned up with ``rm -rf data``. Local user commands inherited the
service's working directory (the install root), so that relative path resolved
to ``/opt/odin/data`` and deleted Odin's live state.

The isolation proof extracts and reads in a pytest-owned workspace, then
verifies the command's effective cwd without deleting anything. A regression
lands extraction in the fake install and fails the location assertions.
Temporary artifacts are left to pytest's fixture lifecycle, never a recursive
shell deletion. This proves workspace routing, not deletion-command behavior.
"""

from __future__ import annotations

import time
import zipfile
from pathlib import Path

import pytest

from src.config.schema import ToolsConfig
from src.tools.executor import ToolExecutor


@pytest.fixture
def fake_install(tmp_path: Path) -> Path:
    """A stand-in for /opt/odin, complete with the data dir that got wiped."""
    install = tmp_path / "fake-install"
    (install / "data").mkdir(parents=True)
    (install / "data" / "sentinel").write_text("live odin state", encoding="utf-8")
    return install


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "workspace"
    ws.mkdir(mode=0o700)
    return ws


@pytest.fixture
def ae2_jar(tmp_path: Path) -> Path:
    """A jar shaped like the real one: its internal layout starts with data/."""
    jar = tmp_path / "appliedenergistics2-19.2.17.jar"
    with zipfile.ZipFile(jar, "w") as zf:
        zf.writestr(
            "data/ae2/recipe/network/blocks/pattern_providers_interface.json",
            '{"type": "ae2:shaped"}',
        )
        zf.writestr("data/ae2/recipe/network/crafting/cpu_crafting_unit.json", "{}")
    return jar


# --- validation: fail closed -------------------------------------------------


# --- incident workspace routing, without destructive shell commands ----------


# --- background processes: the alternate route -------------------------------


# --- scoping: remote execution is untouched ----------------------------------


def _executor_with_workspace(workspace: Path, protected: Path):
    """A ToolExecutor whose local commands run in ``workspace``."""
    from src.config.schema import ToolHost

    config = ToolsConfig(
        local_working_dir=str(workspace),
        # A resolvable localhost so tests drive the PRODUCTION dispatch route
        # rather than the shared _exec_command primitive.
        hosts={"localhost": ToolHost(address="127.0.0.1")},
    )
    executor = ToolExecutor(config=config)
    # Protected roots are normally derived from the running app; point them at
    # the fixture so the test exercises real validation against a fake install.
    executor._protected_roots = lambda: [str(protected)]  # type: ignore[method-assign]
    return executor


async def _run_command(executor, command: str) -> tuple[int, str]:
    """Drive the REAL run_command tool, end to end.

    Deliberately not `_exec_command`: since round 8 the workspace is opt-in at
    the call site, because that shared primitive also backs apply_patch and PDF
    host reads, whose cwd semantics
    must not change. Testing the primitive would therefore no longer prove
    that the tool Odin actually calls gets the workspace — removing
    `use_workspace=True` from the run_command handler has to fail these tests.
    """
    result = await executor.execute("run_command", {"command": command, "host": "localhost"})
    return (0 if result.ok else 1), str(result.output)


# --- protected roots: real deployment shapes --------------------------------


def _symlinked_checkout_layout(tmp_path: Path) -> tuple[Path, Path]:
    workspace = tmp_path / "workspace"
    workspace.mkdir(mode=0o700)
    real_install = tmp_path / "real-install"
    real_install.mkdir()
    checkout = workspace / "checkout"
    checkout.symlink_to(real_install, target_is_directory=True)
    return workspace, checkout


# --- provisioning: the repo must ship installable ---------------------------


# --- workspace growth metrics (the operational half of "no auto-prune") -----


def _metrics_after_refresh(executor, timeout: float = 5.0) -> dict[str, float]:
    """Scrape, wait for the off-thread usage walk, scrape again.

    Usage is refreshed in the background because this directory never prunes,
    so the walk must not run on
    the calling thread. Tests that assert on usage therefore have to let the
    refresh land.
    """
    executor.get_workspace_metrics()
    deadline = time.monotonic() + timeout
    while executor._workspace_usage_cache is None and time.monotonic() < deadline:
        time.sleep(0.02)
    return executor.get_workspace_metrics()


# --- upgrade seamlessness: fresh installs AND updates ------------------------


# --- round 4: the paths that would have broken YOUR live install ------------


# --- round 5: one authoritative provisioner, and the bootstrap it must survive


def _fake_bot(workspace: Path, install: Path):
    """A bot-shaped object exposing only what the preflight reads."""

    class _Tools:
        local_working_dir = str(workspace)
        audit_log_path = str(install / "data" / "audit.jsonl")
        trajectory_path = str(install / "data" / "trajectories")

    class _Config:
        tools = _Tools()

    class _Bot:
        config = _Config()

    return _Bot()


# --- Round 6: the entrypoint and the protected-root contract ------------------

_ENTRYPOINT_DRIVER = r"""
import json, os, re, runpy, sys
from pathlib import Path

repo, tmp, ws = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])

# Env vars the shipped template substitutes; values are irrelevant, presence is not.
template = (Path(repo) / "config.yml").read_text()
for name in set(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", template)):
    os.environ.setdefault(name, "test-value")

import yaml
# The config lives in its own directory: since round 9 the ACTIVE config
# file's directory is protected, and production keeps config.yml inside the
# install root (already protected) with the workspace elsewhere.
(tmp / "etc").mkdir(exist_ok=True)
cfg = tmp / "etc" / "config.yml"
parsed = yaml.safe_load(template)
parsed.setdefault("tools", {})["local_working_dir"] = str(ws)
cfg.write_text(yaml.safe_dump(parsed))

os.chdir(tmp)
observed = {}

class _StopStartup(Exception):
    pass

import src.discord.client as client_module

class _RecordingBot:
    def __init__(self, *a, **k):
        # THE assertion point: by the time anything that can run a command
        # exists, the workspace must already be there.
        observed["workspace_at_bot_construction"] = ws.is_dir()
        raise _StopStartup()

client_module.OdinBot = _RecordingBot
sys.argv = ["src", str(cfg)]
try:
    runpy.run_module("src", run_name="__main__")
except _StopStartup:
    observed["reached_bot_construction"] = True
except BaseException as exc:
    observed["error"] = f"{type(exc).__name__}: {exc}"

print("RESULT " + json.dumps(observed))
"""


def _relocated_data_layout(tmp_path: Path) -> dict[str, Path]:
    """The packaged shape that defeated the per-caller root derivations.

    install/data is a SYMLINK to the live-data directory (as /opt/odin/data ->
    /var/lib/odin is), audit and trajectories are configured somewhere else
    entirely, and the proposed workspace sits beside live memory.json.
    """
    install = tmp_path / "install"
    live = tmp_path / "var-lib-odin"
    elsewhere = tmp_path / "elsewhere"
    for directory in (install, live, elsewhere):
        directory.mkdir()
    (live / "memory.json").write_text("{}")
    (install / "data").symlink_to(live)
    return {
        "install": install,
        "live": live,
        "memory": live / "memory.json",
        "audit": elsewhere / "audit.jsonl",
        "trajectory": elsewhere / "trajectories",
        "workspace": live / "workspace",
    }


# --- Round 8: protected roots come from the FULL live configuration ---------


def _config_with(**overrides):
    """A real Config, so the derivation is exercised against production shape."""
    from src.config.schema import Config

    return Config(discord={"token": "test-token"}, **overrides)


# --- Round 9: the last arbitrary-command route, and the live config file -----


# --- The complete set of local-execution routes, held closed -----------------

# Every module in src/ that spawns a local process, and why it does or does not
# use the command workspace. Odin's reviews found bypasses one at a time
# (round 9: SkillContext.run_on_host); this holds the whole surface closed, so
# a NEW spawn site has to be classified rather than silently inheriting the
# process cwd.
_SPAWN_PRIMITIVES = {
    "create_subprocess_shell",
    "create_subprocess_exec",
    "run",  # subprocess.run
    "Popen",
    "system",  # os.system
    # Process REPLACEMENT counts too: it is how the self-update restarts, and
    # it carries the cwd forward into the new image.
    "execv",
    "execve",
    "execvp",
    "execvpe",
    "execl",
    "execle",
    "execlp",
}

_CLASSIFIED_SPAWN_SITES: dict[str, str] = {
    # --- uses the workspace -------------------------------------------------
    "src/tools/ssh.py": "run_local_command — takes cwd from the caller; THE seam",
    "src/tools/local_supervisor.py": "fixed absolute -I helper; forwards validated cwd/env",
    "src/tools/local_supervisor_worker.py": "shell owner inherits caller-validated cwd/env",
    "src/desktop/platform/macos_jobs.py": "fixed helper argv, forwards validated command cwd",
    "src/desktop/platform/macos_supervisor_worker.py": "runs the command with the supplied cwd",
    "src/desktop/platform/windows_exec.py": "uses the selected command workspace for local jobs",
    # --- deliberately does not ----------------------------------------------
    "src/desktop/platform/windows_process.py": "isolated job watchdog with fixed code and handles",
    "src/audio/_worker.py": (
        "fixed bubblewrap argv and cwd=/; only anonymous media descriptors, no user paths"
    ),
    "src/tools/handlers/binary_regular.py": (
        "argv-form ssh to run a fixed remote reader on an explicit absolute file path"
    ),
    "src/tools/ssh_pool.py": "argv-form ssh control-socket management, no user command text",
    "src/tools/hosts/control.py": (
        "argv-form ssh-keyscan/ssh-keygen/ssh enrollment probes with validated endpoint fields "
        "and fixed commands; no user shell command or relative workspace path"
    ),
    "src/tools/windows_host/transport.py": (
        "argv-form ssh to a Windows PC; the loader and PowerShell execute remotely"
    ),
    "src/tools/windows_host/on_pc/run_once.py": "runs on the remote PC to start its PowerShell",
    "src/tools/windows_host/on_pc/apart.py": "runs on the remote PC to start its job keeper",
    "src/desktop/platform/windows_remote.py": "OpenSSH transport for a remote command or file",
    "src/desktop/platform/windows_desktop.py": "ssh-keygen with explicit profile key path",
    "src/desktop/provisioning.py": "ssh-keygen with explicit profile key path",
    "src/desktop/computer_binding.py": "isolated X11 probe with fixed script and display argv",
    "src/desktop/workspace_diagnostics.py": "fixed git argv with explicit workspace root",
    "src/desktop/platform/macos_audio.py": "isolated audio worker with explicit media input",
    "src/desktop/platform/windows_audio_source.py": "remote media read over argv-form SSH",
    "src/runtime/pdf_resources.py": "isolated PDF runtime probe with explicit resource path",
    "src/computer/runtime/x11_launcher.py": "controlled X11 launch, not the command pipeline",
    "src/tools/mcp/transport_stdio.py": (
        "operator-configured MCP server process, not a user command; spawns "
        "with an allowlisted env, an owned process group, and an explicit "
        "validated cwd (never Odin's process cwd implicitly)"
    ),
    "src/desktop/skill_install.py": "standalone pip dependency install with explicit argv",
    "src/tools/workspace.py": "`sudo -n install -d` provisioning the workspace itself",
    # Fixed-profile experimental desktop runtime, not arbitrary command routes.
    # This is cwd/argv accounting, NOT approval of desktop safety or API wiring.
    "src/computer/runtime/backend.py": (
        "enabled-only launch of an absolute supervisor.py via isolated Python (-I), "
        "validated session/profile and clean env; inherits cwd but accepts no shell "
        "or relative user path; input is confined by the owned private sandbox"
    ),
    "src/computer/accessibility_status.py": (
        "read-only fixed loginctl and busctl property probes with bounded output/time, "
        "minimal environment and operator UID binding; optional explicit sudo transport; "
        "no shell, model command, desktop enumeration or relative workspace path"
    ),
    "src/computer/runtime/recovery.py": (
        "read-only systemctl show with exact durable owned unit identity and fixed argv; "
        "no model command, no relative path, no input or termination"
    ),
    "src/computer/runtime/x11_attached.py": (
        "fixed absolute -I capture/guardian helper paths, operator-configured explicit "
        "display/auth with clean env and optional explicit sudo; no shell or model cwd"
    ),
    "src/computer/runtime/x11_guardian.py": (
        "fixed absolute -I injector helper with private socket, finite lease and "
        "owned input ledger; no model command, arbitrary executable or relative path"
    ),
    "src/computer/runtime/supervisor.py": (
        "fixed systemd-run/bwrap profile and systemctl control argv (optional sudo -n); "
        "validated generated unit names, clean env, no user command; host control "
        "processes inherit cwd, sandbox profile explicitly chdirs to /workspace"
    ),
    "src/computer/runtime/worker.py": (
        "internal spawn helper called only for fixed dbus-daemon/Xvfb/openbox argv; "
        "requires /runtime and uid 65534, inherits sandbox /workspace cwd and fixed "
        "env; wire operations do not expose spawn or arbitrary command execution"
    ),
    "src/computer/runtime/primitives.py": (
        "fixed absolute xdotool plus allowlisted drawing/xed launch argv, explicit "
        "/workspace cwd and :77 env; input uses validated arguments and type -- text, "
        "not a shell; containment depends on worker/profile, not this helper alone"
    ),
    "src/computer/runtime/wayland_guardian.py": (
        "operator-pinned trusted native guardian and inherited EI FD; absolute argv, "
        "sanitized environment, UID drop, no shell or arbitrary command; writes only IPC"
    ),
    "src/computer/runtime/wayland_portal.py": (
        "fixed absolute system-Python helper, private socketpair, explicit bus/UID binding; "
        "no arbitrary program or shell, reads source only and writes bounded IPC"
    ),
    "src/computer/runtime/hyprland_capture.py": (
        "explicit trusted native capture helper with inherited authenticated "
        "Wayland FD, bounded argv, empty display environment and explicit / cwd; "
        "no shell or relative file output, only anonymous SHM and bounded stdout; "
        "native backend establishes compositor scope and helper trust before admission"
    ),
    "src/computer/runtime/hyprland_guardian.py": (
        "operator-pinned root-owned native VP/VK guardian, absolute executable argv, "
        "explicit UID and kernel-authenticated native socket paths, sanitized env "
        "and explicit / cwd; no shell, arbitrary program, or relative user path; "
        "compositor companion enforces bounded native input scope and release"
    ),
    "src/computer/runtime/wayland_probe.py": (
        "fixed installed inert probe gate with generated private marker; absolute helper "
        "argv, private tempdir and bwrap-owned cwd, no caller-provided commands"
    ),
    "src/computer/runtime/assets/wayland_probe_gate.py": (
        "private parent-owned launch gate for fixed bwrap argv; subreaper and parent-death "
        "fence; launched workload has private namespaces and /home/probe cwd"
    ),
    "src/computer/runtime/assets/wayland_probe_session.py": (
        "only inside verified private bwrap namespace, fixed GNOME/Xvfb/GTK probe argv; "
        "private /home/probe cwd, no host display/bus/devices or arbitrary command input"
    ),
}


def _modules_that_spawn_processes() -> set[str]:
    """Every src/ module calling a process-spawning primitive, by AST.

    AST rather than grep so comments, docstrings and this test's own tables
    cannot register as spawn sites.
    """
    import ast

    repo = Path(__file__).resolve().parents[1]
    found: set[str] = set()
    for path in sorted((repo / "src").rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover - src must always parse
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not isinstance(func, ast.Attribute) or func.attr not in _SPAWN_PRIMITIVES:
                continue
            # `subprocess.run` / `os.system` / `asyncio.create_subprocess_*`
            # only — not arbitrary `.run(...)` methods on unrelated objects.
            owner = func.value
            owner_name = getattr(owner, "id", None) or getattr(owner, "attr", None)
            if func.attr in {"run", "Popen"} and owner_name != "subprocess":
                continue
            if func.attr == "system" and owner_name != "os":
                continue
            if func.attr.startswith("exec") and owner_name != "os":
                continue
            found.add(path.relative_to(repo).as_posix())
    return found


def test_every_local_execution_route_is_classified() -> None:
    """Require a workspace decision for every spawn site, including remote-only code."""
    assert _modules_that_spawn_processes() == set(_CLASSIFIED_SPAWN_SITES)


# --- Every _exec_command / _run_on_host CALLER classified --------------------

# The route-classification test above covers where processes are SPAWNED. This
# covers who ASKS for one, which is the axis Odin's round-10 review found twice
# (validate_action and apply_patch both reached the install cwd through the
# shared helpers). A call site is either a raw user-command route that opts
# into the workspace, or it must say why it does not.
_CLASSIFIED_COMMAND_CALLERS: dict[tuple[str, str], str] = {
    # --- opt in: arbitrary user-supplied command text -----------------------
    ("src/tools/handlers/system.py", "_handle_run_command"): "WORKSPACE",
    ("src/tools/handlers/system.py", "_execute_script"): "WORKSPACE",
    ("src/tools/handlers/system.py", "_run_one"): "WORKSPACE",  # run_command_multi
    # CONDITIONAL: forwards run_bundle's per-check decision — command
    # checks opt in, fixed-shape probes keep process cwd (round 11).
    ("src/tools/handlers/validation.py", "_exec"): "CONDITIONAL",
    ("src/desktop/platform/windows_exec.py", "run_local_script"): "WORKSPACE",
    ("src/desktop/platform/windows_tools.py", "_exec"): "CONDITIONAL",
    ("src/desktop/platform/windows_helpers.py", "probe"): "remote curl probe",
    # The branch-freshness git commands for a failed test run where that test
    # ran (#699): never in Odin's own install directory.
    ("src/tools/executor.py", "exec_where_tests_run"): "WORKSPACE",
    # --- do not: fixed command shapes with caller-supplied absolute paths ----
    ("src/tools/handlers/browser_web.py", "_handle_http_probe"): "fixed curl argv",
    ("src/tools/handlers/files_docs.py", "_handle_read_file"): "reads a caller-given path",
    ("src/tools/handlers/files_docs.py", "_handle_apply_patch"): "explicit absolute root enforced",
    # analyze_pdf and analyze_image no longer appear here: they read host
    # binaries through ssh.read_binary_file, not the text command pipeline,
    # because base64 over that pipeline was truncated at MAX_OUTPUT_CHARS
    # (adversarial review of v3.65.1).
    # --- plumbing -----------------------------------------------------------
    ("src/tools/executor.py", "_exec_remote_target"): (
        "remote managed-process protocol with fixed /tmp paths; no local workspace"
    ),
    ("src/tools/executor.py", "_exec_remote_target_once"): (
        "remote managed-process start (single direct attempt) with fixed /tmp paths; "
        "no local workspace"
    ),
    ("src/tools/executor.py", "_run_on_host"): "CONDITIONAL",  # forwards its caller's decision
    ("src/tools/executor.py", "__init__"): "HandlerDeps lambdas forwarding **kwargs",
}


def _command_call_sites() -> dict[tuple[str, str], list[str]]:
    """(file, enclosing function) -> category of EVERY call, in order.

    Per call, not per function: an OR over a function's calls let an opted-in
    function silently gain a second, unopted call (PR #239 round-11 review).
    Categories: "true" (constant opt-in), "dynamic" (forwards a decision made
    upstream), "none" (no opt-in).
    """
    import ast

    repo = Path(__file__).resolve().parents[1]
    sites: dict[tuple[str, str], list[str]] = {}
    for path in sorted((repo / "src").rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover
            continue
        parents: dict[ast.AST, ast.AST] = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[child] = node
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not isinstance(func, ast.Attribute):
                continue
            if func.attr not in {"_exec_command", "_run_on_host"}:
                continue
            enclosing = "<module>"
            walker: ast.AST | None = node
            while walker is not None:
                if isinstance(walker, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    enclosing = walker.name
                    break
                walker = parents.get(walker)
            category = "none"
            for kw in node.keywords:
                if kw.arg != "use_workspace":
                    continue
                if isinstance(kw.value, ast.Constant):
                    category = "true" if kw.value.value is True else "none"
                else:
                    # A forwarded variable/attribute: the decision is made
                    # upstream (run_bundle's per-check flag).
                    category = "dynamic"
            key = (path.relative_to(repo).as_posix(), enclosing)
            sites.setdefault(key, []).append(category)
    return sites


def test_every_command_caller_is_classified() -> None:
    """Every individual call must opt in, forward the decision, or be a fixed probe."""
    actual = _command_call_sites()
    assert set(actual) == set(_CLASSIFIED_COMMAND_CALLERS)
    for key, classification in _CLASSIFIED_COMMAND_CALLERS.items():
        expected = {"WORKSPACE": "true", "CONDITIONAL": "dynamic"}.get(classification, "none")
        assert set(actual[key]) == {expected}, (key, actual[key])


class _NoThread:
    def start(self) -> None:  # pragma: no cover - never reached when single-flight holds
        raise AssertionError("thread should not have been started")


# --- The operator-visible surface: startup diagnostics and the template ------


# --- Round 11: per-check-type workspace, and symlinked launch ancestors ------


def _unprovisionable(tmp_path: Path) -> Path:
    """A path that CANNOT be created under any identity.

    Deliberately not "a missing parent": provision_workspace falls back to
    `sudo -n install -d`, which creates parent chains, so on a runner with
    passwordless sudo (GitHub Actions) that premise silently evaporates and the
    test asserts nothing. A parent that is a regular FILE defeats both mkdir
    and install -d, as root or otherwise — verified under both.
    """
    blocker = tmp_path / "blocker-file"
    blocker.write_text("not a directory", encoding="utf-8")
    return blocker / "ws"


