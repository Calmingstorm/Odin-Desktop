from __future__ import annotations

import ast
import asyncio
import contextvars
import functools
import importlib.util
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterator
from concurrent.futures import Future, wait
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from importlib.metadata import PackageNotFoundError, distribution, distributions
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from jsonschema.validators import validator_for
from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion

from ..async_utils import to_thread_settled
from ..desktop.paths import private_directory
from ..llm.secret_scrubber import is_credential_key, scrub_output_secrets
from ..odin_log import get_logger
from .defs.agent_only import AGENT_ONLY_TOOL_NAMES
from .execution_outcome import ToolFailure
from .registry import TOOLS
from .skill_context import ResourceTracker, SkillContext

if TYPE_CHECKING:
    from .executor import ToolExecutor

log = get_logger("skills")

SKILL_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,49}$")
# Agent-only built-ins sit outside TOOLS but stay reserved: a skill can never shadow one.
BUILTIN_TOOL_NAMES = {t["name"] for t in TOOLS} | AGENT_ONLY_TOOL_NAMES
SKILL_EXECUTE_TIMEOUT = 120  # seconds
MAX_SKILL_OUTPUT_CHARS = 50000  # truncate skill output beyond this


class SkillBusy(ToolFailure):
    """Another change of this skill, or a reload, is still running; this one changed nothing."""


def validate_skill_definition(definition: Any) -> None:
    """Validate the runtime tool contract, not Python's trusted loading behavior."""
    if not isinstance(definition, dict):
        raise ValueError("SKILL_DEFINITION must be an object")
    name = definition.get("name")
    if not isinstance(name, str) or not SKILL_NAME_PATTERN.fullmatch(name):
        raise ValueError("SKILL_DEFINITION.name must be a valid skill name")
    if name in BUILTIN_TOOL_NAMES:
        raise ValueError("SKILL_DEFINITION.name conflicts with a built-in tool")
    if not isinstance(definition.get("description"), str):
        raise ValueError("SKILL_DEFINITION.description must be a string")
    schema = definition.get("input_schema")
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise ValueError("SKILL_DEFINITION.input_schema must be an object schema")
    # JSON round-trip also rejects non-JSON values before provider conversion.
    json.dumps(schema, allow_nan=False)
    validator_for(schema).check_schema(schema)

    def check_required(node: Any) -> None:
        if isinstance(node, dict):
            if "required" in node and "properties" in node:
                if any(key not in node["properties"] for key in node["required"]):
                    raise ValueError("input_schema.required refers to an undefined property")
            for value in node.values():
                check_required(value)
        elif isinstance(node, list):
            for value in node:
                check_required(value)

    check_required(schema)

# Supported metadata keys in SKILL_DEFINITION (beyond the required ones).
_METADATA_KEYS = ("version", "author", "homepage", "tags", "dependencies", "config_schema")

# Valid semantic version pattern (loose — major.minor.patch with optional pre-release).
_SEMVER_PATTERN = re.compile(r"^\d+\.\d+\.\d+(?:[-+].+)?$")

# Supported types for config_schema fields.
_CONFIG_FIELD_TYPES = frozenset({"string", "integer", "number", "boolean"})

# Dependency resolution limits.
MAX_SKILL_DEPENDENCIES = 10
_PIP_INSTALL_TIMEOUT = 120  # seconds

# PEP 508 simplified: package names start with letter/digit, may contain .-_
_PACKAGE_NAME_RE = re.compile(r"^([A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?)")

# URL install limits.
MAX_SKILL_DOWNLOAD_BYTES = 256 * 1024  # 256 KB max skill file size
_URL_DOWNLOAD_TIMEOUT = 30  # seconds
_ALLOWED_URL_SCHEMES = frozenset({"http", "https"})

# Modules/builtins a URL-sourced skill must not use. Local create_skill is
# trusted (owner-authored) and stays unrestricted; install_skill fetches code
# from a prompt-influenceable URL, so URL installs get this AST denylist as
# defense-in-depth against injected-instruction RCE.
_URL_SKILL_DENIED_IMPORTS = frozenset(
    {
        "os",
        "subprocess",
        "socket",
        "sys",
        "ctypes",
        "shutil",
        "multiprocessing",
        "importlib",
        "pty",
        "fcntl",
        "resource",
        "signal",
        # Added: low-level / interpreter-escape modules the original list missed
        # (e.g. `import posix; posix.system(...)`, `runpy.run_path`, pickle/marshal
        # code execution, pdb shell-out).
        "posix",
        "nt",
        "builtins",
        "runpy",
        "pdb",
        "pickle",
        "marshal",
        "code",
        "codeop",
        "gc",
        "cProfile",
        "commands",
        "popen2",
    }
)
_URL_SKILL_DENIED_CALLS = frozenset({"eval", "exec", "compile", "__import__", "open"})
# Attribute-form calls a URL skill must not make — catches things the bare-Name
# check missed, e.g. `builtins.__import__("os")`, `x.system(...)`, `y.popen(...)`.
_URL_SKILL_DENIED_ATTR_CALLS = frozenset(
    {
        "system",
        "popen",
        "popen2",
        "popen3",
        "spawn",
        "spawnl",
        "spawnv",
        "execv",
        "execve",
        "execl",
        "fork",
        "__import__",
        "run_path",
        "run_module",
        "loads",
        "load",  # pickle/marshal deserialization
    }
)
# Dunder escape hatches (sandbox breakouts) denied anywhere in URL skills.
_URL_SKILL_DENIED_DUNDERS = frozenset(
    {
        "__import__",
        "__builtins__",
        "__globals__",
        "__subclasses__",
        "__bases__",
        "__mro__",
        "__code__",
        "__loader__",
    }
)


def _scan_url_skill_ast(code: str) -> list[str]:
    """Return denylisted constructs found in URL-sourced skill code (empty = clean)."""
    violations: set[str] = set()
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return []  # syntax errors are reported separately by validate_skill_code
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in _URL_SKILL_DENIED_IMPORTS:
                    violations.add(f"import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] in _URL_SKILL_DENIED_IMPORTS:
                violations.add(f"from {node.module} import ...")
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in _URL_SKILL_DENIED_CALLS:
                violations.add(f"{func.id}()")
            elif isinstance(func, ast.Attribute) and func.attr in _URL_SKILL_DENIED_ATTR_CALLS:
                violations.add(f".{func.attr}()")
        elif isinstance(node, ast.Attribute) and node.attr in _URL_SKILL_DENIED_DUNDERS:
            violations.add(f".{node.attr}")
        elif isinstance(node, ast.Name) and node.id in _URL_SKILL_DENIED_DUNDERS:
            violations.add(node.id)
    return sorted(violations)


def _parse_package_name(spec: str) -> str:
    """Extract base package name from a pip requirement specifier.

    E.g. ``"requests>=2.0"`` → ``"requests"``, ``"Pillow[jpeg]"`` → ``"Pillow"``.
    """
    # Strip extras brackets first
    base = spec.strip().split("[")[0]
    m = _PACKAGE_NAME_RE.match(base)
    return m.group(1) if m else ""


def is_safe_dependency_spec(spec: str) -> bool:
    """Reject pip specs that let a skill run arbitrary code at install time.

    A PEP 508 direct reference (``pkg @ https://attacker/x.tar.gz``), a VCS URL
    (``git+https://...``), a bare URL, or a local path all make pip build an
    sdist and execute the attacker's setup.py as the runtime user. Only allow
    ``name[extras]<version-specifier>`` from a package index.
    """
    s = spec.strip()
    if not s:
        return False
    # Direct references, URLs, VCS, path installs, env markers, shell metachars.
    lowered = s.lower()
    if (
        "@" in s
        or "://" in s
        or ";" in s  # environment markers / command chaining
        or s.startswith("-")  # pip options (-e, --index-url, etc.)
        or "/" in s
        or "\\" in s
        or any(lowered.startswith(v + "+") for v in ("git", "hg", "svn", "bzr"))
        or any(c in s for c in "\r\n\x00")
    ):
        return False
    try:
        requirement = Requirement(s)
    except InvalidRequirement:
        return False
    return requirement.url is None and requirement.marker is None


def _is_package_installed(spec: str, _seen: set[str] | None = None) -> bool:
    """Check the installed version and dependencies required by extras."""
    try:
        requirement = Requirement(spec)
        if requirement.url is not None:
            return False
        installed = distribution(requirement.name)
        if requirement.specifier and not requirement.specifier.contains(installed.version):
            return False
        if requirement.extras:
            declared = {canonicalize_name(extra) for extra in
                        installed.metadata.get_all("Provides-Extra", [])}
            if not {canonicalize_name(extra) for extra in requirement.extras} <= declared:
                return False
            seen = set() if _seen is None else _seen.copy()
            if str(requirement) in seen:
                return True
            seen.add(str(requirement))
            for dependency in installed.requires or []:
                child = Requirement(dependency)
                if child.marker is None or any(
                    child.marker.evaluate({"extra": extra})
                    for extra in ["", *requirement.extras]
                ):
                    child.marker = None
                    if not _is_package_installed(str(child), seen):
                        return False
        return True
    except (PackageNotFoundError, InvalidRequirement, InvalidVersion):
        return False


def _pip_failure_output(stdout: str | bytes | None, stderr: str | bytes | None) -> str:
    """Keep pip's explanation without reflecting authenticated index credentials."""
    parts = [value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value
             for value in (stdout, stderr) if value]
    output = "\n".join(parts).strip()
    # Pip/plugins can echo inherited credentials without an identifying key.
    # Apply the copied credential-key rule, even for short/non-pattern tokens.
    values = {value for key, value in os.environ.items() if value and is_credential_key(key)}
    for value in sorted(values, key=len, reverse=True):
        output = output.replace(value, "[REDACTED]")
    # The copied scrubber covers credential assignments and token formats, but
    # HTTP index URL userinfo needs masking too (pip does not always mask it).
    output = re.sub(r"(https?://)[^/\s]+@", r"\1[REDACTED]@", output,
                    flags=re.IGNORECASE)
    return scrub_output_secrets(output)


def _install_packages(specs: list[str], timeout: int = _PIP_INSTALL_TIMEOUT,
                      target: Path | None = None) -> tuple[bool, str]:
    """Retained Odin pip installation, into ``target`` when one is given.

    Authoring admission belongs to the caller, not a requirement string. Keep
    the upstream index-only spec policy and timeout; no extra Desktop consent.
    Desktop's runtime is read-only and replaced on upgrade, so a skill's
    packages go to the profile's own folder (``target``) instead.
    """
    if len(specs) > MAX_SKILL_DEPENDENCIES or any(
        not isinstance(spec, str) or not is_safe_dependency_spec(spec) for spec in specs
    ):
        return False, "Invalid skill dependency specification."
    if not specs:
        return True, ""
    destination: list[str] = []
    if target is not None:
        private_directory(target)
        destination = ["--target", str(target), "--upgrade"]
    # pip runs under this interpreter's own isolation and no-bytecode flags: a sealed,
    # user-writable runtime (Desktop's, started -I -B) must not get bytecode written into it.
    # pip's own children (a source package's build hooks) get no flags, so the environment
    # carries the no-bytecode rule to them. UTF-8 mode too (Desktop's Windows engine runs -X
    # utf8): pip then writes the UTF-8 its text-mode output below is read as.
    flags = [*(["-I"] if sys.flags.isolated else []),
             *(["-B"] if sys.dont_write_bytecode else []),
             *(["-X", "utf8"] if sys.flags.utf8_mode else [])]
    # Only then: a plain interpreter's call (Odin's) stays exactly as it was.
    environment = ({"env": {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}}
                   if sys.dont_write_bytecode else {})
    from ..desktop.skill_install import InstallCancelledError, run_pip

    try:
        result = run_pip(
            target,
            [sys.executable, *flags, "-m", "pip", "install", "--quiet",
             "--disable-pip-version-check", *destination, *specs],
            timeout=timeout, **environment,
        )
        if result.returncode == 0:
            if target is not None:
                _use_packages(target)
                importlib.invalidate_caches()  # the new packages' folders are importable now
            return True, ""
        return False, (_pip_failure_output(result.stdout, result.stderr)
                       or "pip installation failed")
    except InstallCancelledError:
        raise
    except subprocess.TimeoutExpired as exc:
        output = _pip_failure_output(exc.stdout, exc.stderr)
        return False, f"pip install timed out after {timeout}s" + (f"\n{output}" if output else "")
    except Exception:
        return False, "pip installation could not start"


def _use_packages(target: Path) -> None:
    """Make a profile's skill packages importable, after the runtime's own packages:
    a skill's package never shadows one the engine itself uses."""
    if target.is_dir() and str(target) not in sys.path:
        sys.path.append(str(target))


def _runtime_conflict(spec: str, target: Path,
                      _seen: set[str] | None = None) -> tuple[str, str] | None:
    """The first requirement in ``spec``'s active graph that the profile's folder satisfies
    but the runtime's own copy, which comes first, doesn't: that requirement and the runtime's
    version. The graph is ``spec`` and, as ``_is_package_installed`` follows it, what its
    requested extras require."""
    try:
        requirement = Requirement(spec)
        effective = distribution(requirement.name)
        if requirement.specifier and not requirement.specifier.contains(effective.version):
            name = canonicalize_name(requirement.name)
            held = next((dist for dist in distributions(path=[str(target)])
                         if canonicalize_name(dist.metadata["Name"] or "") == name), None)
            if held is not None and requirement.specifier.contains(held.version):
                return str(requirement), effective.version
            return None
        seen = set() if _seen is None else _seen
        if not requirement.extras or str(requirement) in seen:
            return None
        seen.add(str(requirement))
        for dependency in effective.requires or []:
            child = Requirement(dependency)
            if child.marker is None or any(child.marker.evaluate({"extra": extra})
                                           for extra in ["", *requirement.extras]):
                child.marker = None
                if found := _runtime_conflict(str(child), target, seen):
                    return found
    except (PackageNotFoundError, InvalidRequirement, InvalidVersion):
        return None
    return None


def _conflict_diagnostic(spec: str, conflict: tuple[str, str]) -> SkillDiagnostic:
    needed, runtime = conflict
    through = "" if needed == spec else f" needs {needed!r} through its extras, which"
    return SkillDiagnostic(
        "error",
        f"Dependency {spec!r}{through} conflicts with Odin's own copy of that package "
        f"({runtime}). A skill's packages never replace one Odin uses, so use a version range "
        f"that includes {runtime}.",
    )


def _extract_dependencies_from_source(source: str) -> list[str]:
    """Extract ``dependencies`` from ``SKILL_DEFINITION`` dict in source without executing.

    Uses AST literal eval so only works for literal dict definitions.  Returns
    empty list if the definition is dynamic or dependencies key is absent.
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "SKILL_DEFINITION":
                    try:
                        value = ast.literal_eval(node.value)
                        if isinstance(value, dict):
                            deps = value.get("dependencies", [])
                            if isinstance(deps, list) and all(isinstance(d, str) for d in deps):
                                return deps
                    except (ValueError, TypeError):
                        pass
    return []


def _extract_skill_name_from_source(source: str) -> str:
    """Statically read SKILL_DEFINITION['name'] without executing the module.

    install_skill used to exec() URL-sourced code just to read the name, which
    runs any module-level payload before the file is even persisted. The name
    is a literal, so ast.literal_eval gets it without execution."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return ""
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "SKILL_DEFINITION":
                    try:
                        value = ast.literal_eval(node.value)
                    except (ValueError, TypeError):
                        return ""
                    if isinstance(value, dict):
                        name = value.get("name", "")
                        return name if isinstance(name, str) else ""
    return ""


def resolve_dependencies(
    deps: list[str], target: Path | None = None,
) -> tuple[list[str], list[str], list[SkillDiagnostic]]:
    """Resolve skill pip dependencies, installing missing ones into ``target`` if given.

    Returns ``(already_installed, newly_installed, diagnostics)``.
    """
    diagnostics: list[SkillDiagnostic] = []

    if not deps:
        return [], [], diagnostics
    if target is not None:
        _use_packages(target)

    if len(deps) > MAX_SKILL_DEPENDENCIES:
        diagnostics.append(
            SkillDiagnostic(
                "error",
                f"Too many dependencies ({len(deps)}). Maximum is {MAX_SKILL_DEPENDENCIES}.",
            )
        )
        return [], [], diagnostics

    already_installed: list[str] = []
    to_install: list[str] = []

    for spec in deps:
        # Block install-time RCE via direct-reference / URL / VCS / path specs
        # BEFORE anything reaches pip.
        if not is_safe_dependency_spec(spec):
            diagnostics.append(
                SkillDiagnostic(
                    "error",
                    f"Refused unsafe dependency spec {spec!r}: only plain "
                    "'name[extras]<version>' from a package index is allowed "
                    "(no URLs, @ direct references, VCS, or local paths).",
                )
            )
            return [], [], diagnostics
        name = _parse_package_name(spec)
        if not name:
            diagnostics.append(SkillDiagnostic("warn", f"Invalid dependency spec: {spec!r}"))
            continue
        if _is_package_installed(spec):
            already_installed.append(spec)
        elif target is not None and (conflict := _runtime_conflict(spec, target)):
            diagnostics.append(_conflict_diagnostic(spec, conflict))  # installed before: no repeat
        else:
            to_install.append(spec)

    newly_installed: list[str] = []
    if to_install:
        # Without a target, Odin's one-argument call shape.
        success, output = (_install_packages(to_install) if target is None
                           else _install_packages(to_install, target=target))
        if success:
            newly_installed = to_install
            if target is not None:
                # pip succeeding isn't the skill's package being the one that imports.
                newly_installed = []
                for spec in to_install:
                    if _is_package_installed(spec):
                        newly_installed.append(spec)
                    elif conflict := _runtime_conflict(spec, target):
                        diagnostics.append(_conflict_diagnostic(spec, conflict))
                    else:
                        diagnostics.append(SkillDiagnostic(
                            "error", f"Dependency {spec!r} installed but can't be imported."))
            if newly_installed:
                diagnostics.append(
                    SkillDiagnostic(
                        "warn",
                        f"Auto-installed dependencies: {', '.join(newly_installed)}",
                    )
                )
        else:
            diagnostics.append(
                SkillDiagnostic(
                    "error",
                    f"Failed to install dependencies [{', '.join(to_install)}]: {output}",
                )
            )

    return already_installed, newly_installed, diagnostics


def validate_config_value(field_name: str, field_schema: dict, value: Any) -> str | None:
    """Validate a single config value against its field schema.

    Returns an error string or None if valid.
    """
    ftype = field_schema.get("type", "string")

    # Type check
    if ftype == "string":
        if not isinstance(value, str):
            return f"'{field_name}': expected string, got {type(value).__name__}"
    elif ftype == "integer":
        if not isinstance(value, int) or isinstance(value, bool):
            return f"'{field_name}': expected integer, got {type(value).__name__}"
    elif ftype == "number":
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return f"'{field_name}': expected number, got {type(value).__name__}"
    elif ftype == "boolean":
        if not isinstance(value, bool):
            return f"'{field_name}': expected boolean, got {type(value).__name__}"

    # Enum constraint
    enum = field_schema.get("enum")
    if enum is not None and isinstance(enum, list) and value not in enum:
        return f"'{field_name}': value {value!r} not in allowed values {enum}"

    # Numeric constraints
    if (
        ftype in ("integer", "number")
        and isinstance(value, (int, float))
        and not isinstance(value, bool)
    ):
        minimum = field_schema.get("minimum")
        if minimum is not None and value < minimum:
            return f"'{field_name}': value {value} is below minimum {minimum}"
        maximum = field_schema.get("maximum")
        if maximum is not None and value > maximum:
            return f"'{field_name}': value {value} exceeds maximum {maximum}"

    # String constraints
    if ftype == "string" and isinstance(value, str):
        min_len = field_schema.get("minLength")
        if min_len is not None and len(value) < min_len:
            return f"'{field_name}': length {len(value)} is below minLength {min_len}"
        max_len = field_schema.get("maxLength")
        if max_len is not None and len(value) > max_len:
            return f"'{field_name}': length {len(value)} exceeds maxLength {max_len}"

    return None


def validate_config(schema: dict, values: dict) -> list[str]:
    """Validate a full config dict against a config_schema.

    The schema follows JSON Schema 'object' format:
    {
      "type": "object",
      "properties": {
        "field_name": {"type": "string", "default": "...", "description": "..."},
        ...
      },
      "required": ["field_name"]
    }

    Returns a list of error strings (empty = valid).
    """
    errors: list[str] = []
    properties = schema.get("properties", {})
    required = set(schema.get("required", []))

    # Check required fields
    for req in required:
        if req not in values:
            # Only error if there's no default in the schema
            prop = properties.get(req, {})
            if "default" not in prop:
                errors.append(f"Missing required field '{req}'")

    # Validate each provided value
    for key, value in values.items():
        if key not in properties:
            errors.append(f"Unknown field '{key}'")
            continue
        err = validate_config_value(key, properties[key], value)
        if err:
            errors.append(err)

    return errors


def apply_defaults(schema: dict, values: dict) -> dict:
    """Return config values with defaults filled in from schema."""
    result = dict(values)
    properties = schema.get("properties", {})
    for key, prop in properties.items():
        if key not in result and "default" in prop:
            result[key] = prop["default"]
    return result


class SkillStatus(StrEnum):
    """Lifecycle state of a skill."""

    LOADED = "loaded"
    DISABLED = "disabled"
    ERROR = "error"


@dataclass
class SkillDiagnostic:
    """A warning or error collected during skill load/validation."""

    level: str  # "warn" or "error"
    message: str


@dataclass
class SkillMetadata:
    """Rich metadata parsed from SKILL_DEFINITION."""

    version: str = "0.0.0"
    author: str = ""
    homepage: str = ""
    tags: list[str] = field(default_factory=list)
    dependencies: list[str] = field(default_factory=list)
    config_schema: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_definition(cls, definition: dict) -> tuple[SkillMetadata, list[SkillDiagnostic]]:
        """Parse metadata from a SKILL_DEFINITION dict, collecting diagnostics."""
        diagnostics: list[SkillDiagnostic] = []
        kwargs: dict[str, Any] = {}

        # version
        raw_version = definition.get("version", "0.0.0")
        if isinstance(raw_version, str):
            if raw_version and not _SEMVER_PATTERN.match(raw_version):
                diagnostics.append(
                    SkillDiagnostic(
                        "warn",
                        f"Invalid version '{raw_version}', expected semver (e.g. 1.0.0). "
                        "Using 0.0.0.",
                    )
                )
                kwargs["version"] = "0.0.0"
            else:
                kwargs["version"] = raw_version or "0.0.0"
        else:
            diagnostics.append(SkillDiagnostic("warn", "version must be a string. Using 0.0.0."))
            kwargs["version"] = "0.0.0"

        # author
        raw_author = definition.get("author", "")
        if isinstance(raw_author, str):
            kwargs["author"] = raw_author
        else:
            diagnostics.append(SkillDiagnostic("warn", "author must be a string. Ignored."))

        # homepage
        raw_homepage = definition.get("homepage", "")
        if isinstance(raw_homepage, str):
            kwargs["homepage"] = raw_homepage
        else:
            diagnostics.append(SkillDiagnostic("warn", "homepage must be a string. Ignored."))

        # tags
        raw_tags = definition.get("tags", [])
        if isinstance(raw_tags, list) and all(isinstance(t, str) for t in raw_tags):
            kwargs["tags"] = raw_tags
        elif raw_tags:
            diagnostics.append(SkillDiagnostic("warn", "tags must be a list of strings. Ignored."))

        # dependencies (pip packages)
        raw_deps = definition.get("dependencies", [])
        if isinstance(raw_deps, list) and all(isinstance(d, str) for d in raw_deps):
            kwargs["dependencies"] = raw_deps
        elif raw_deps:
            diagnostics.append(
                SkillDiagnostic("warn", "dependencies must be a list of strings. Ignored.")
            )

        # config_schema (JSON Schema dict)
        raw_cs = definition.get("config_schema", {})
        if isinstance(raw_cs, dict):
            kwargs["config_schema"] = raw_cs
        elif raw_cs:
            diagnostics.append(SkillDiagnostic("warn", "config_schema must be a dict. Ignored."))

        return cls(**kwargs), diagnostics


@dataclass
class SkillExecutionStats:
    """Resource usage from a single skill execution."""

    wall_time_ms: float = 0.0
    output_chars: int = 0
    truncated: bool = False
    tool_calls: int = 0
    http_requests: int = 0
    messages_sent: int = 0
    files_sent: int = 0
    timestamp: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "wall_time_ms": round(self.wall_time_ms, 1),
            "output_chars": self.output_chars,
            "truncated": self.truncated,
            "tool_calls": self.tool_calls,
            "http_requests": self.http_requests,
            "messages_sent": self.messages_sent,
            "files_sent": self.files_sent,
            "timestamp": self.timestamp,
        }


@dataclass
class LoadedSkill:
    name: str
    definition: dict
    execute_fn: Callable
    file_path: Path
    loaded_at: str
    module_name: str = ""
    status: SkillStatus = SkillStatus.LOADED
    metadata: SkillMetadata = field(default_factory=SkillMetadata)
    diagnostics: list[SkillDiagnostic] = field(default_factory=list)
    last_execution: SkillExecutionStats | None = None
    total_executions: int = 0
    source: str | None = field(default=None, repr=False)


def _write_skill_source(path: Path, code: str, *, exclusive: bool = False) -> None:
    """Atomically replace the source, not a link to it in the skills directory.

    ``exclusive`` never replaces a file: it raises FileExistsError instead.
    """
    target = path.resolve()
    try:
        original = target.stat()
    except FileNotFoundError:
        original = None

    # Owner-authored Python may contain credentials: a new source file is private
    # from its first byte. An edit is staged privately until the old permissions
    # can be restored. The staged name is outside startup's *.py scan.
    temporary = target.with_name(f".{uuid4().hex}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    claimed = False
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(code)
            if original is not None and not exclusive:
                stream.flush()
                current = os.fstat(fd)
                owner = original.st_uid, original.st_gid
                if hasattr(os, "fchown") and (current.st_uid, current.st_gid) != owner:
                    with suppress(PermissionError):
                        os.fchown(fd, *owner)
                # Changing ownership can clear mode bits.
                permissions = stat.S_IMODE(original.st_mode)
                if hasattr(os, "fchmod"):
                    os.fchmod(fd, permissions)
                else:
                    temporary.chmod(permissions)
        if exclusive:
            os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            claimed = True
        os.replace(temporary, target)
        claimed = False
    finally:
        if claimed:
            target.unlink(missing_ok=True)
        temporary.unlink(missing_ok=True)


_loading_skill = contextvars.ContextVar("loading_skill", default=False)


class _SkillConnect:
    """Let a skill use connections opened during setup on its execution thread (#177).

    Like the original sqlite3.connect, a callable object does not bind to instances
    when stored on a class.
    """

    def __init__(self, connect):
        functools.update_wrapper(self, connect)

    def __call__(self, *args, **kwargs):
        if _loading_skill.get() and len(args) < 5:  # check_same_thread is argument five
            # A factory with its own constructor gets exactly what the skill passed.
            factory = kwargs.get("factory", sqlite3.Connection)
            if all(getattr(factory, name, None) is getattr(sqlite3.Connection, name)
                   for name in ("__new__", "__init__")):
                kwargs.setdefault("check_same_thread", False)
        return self.__wrapped__(*args, **kwargs)


# The bundled SQLite is serialized. Keep both public aliases stable across
# concurrent loads; only the loading context changes Python's thread check.
sqlite3.connect = sqlite3.dbapi2.connect = _SkillConnect(sqlite3.connect)


class SkillManager:
    """Manages user-created Python skill files in data/skills/."""

    def __init__(
        self,
        skills_dir: str,
        tool_executor: ToolExecutor,
        memory_path: str | None = None,
        tool_timeouts: dict[str, int] | None = None,
        *,
        allowed_urls: tuple[str, ...] = (),
        config_store=None,
        defer_load: bool = False,
    ) -> None:
        self.skills_dir = Path(skills_dir)
        if not self.skills_dir.is_absolute() or ".." in self.skills_dir.parts:
            raise ValueError("skill directory must be an absolute profile path")
        private_directory(self.skills_dir)
        self._config_dir = self.skills_dir / "config"
        private_directory(self._config_dir)
        # Packages skills install, beside the skills (created by the first install).
        self._packages_dir = self.skills_dir.parent / "skill-packages"
        _use_packages(self._packages_dir)
        self._disabled_path = self.skills_dir / ".disabled.json"
        self._executor = tool_executor
        self._tool_timeouts = tool_timeouts or {}
        self._allowed_urls = tuple(url.rstrip("/") for url in allowed_urls)
        self._config_store = config_store
        # Modules from independent profiles must not share Python module slots.
        import hashlib
        self._module_prefix = "odin_skill_" + hashlib.sha256(
            str(self.skills_dir).encode()
        ).hexdigest()[:16] + "_"
        # Derive a separate skill memory file to avoid corrupting the
        # executor's scoped memory structure (global/user_* namespaces).
        if memory_path:
            p = Path(memory_path)
            self._memory_path: str | None = str(p.parent / f"{p.stem}_skills{p.suffix}")
        else:
            self._memory_path = None
        self._skills: dict[str, LoadedSkill] = {}
        self.definition_errors: dict[str, str] = {}
        # ONE lock shared across every SkillContext this manager creates — all
        # contexts write the same <memory>_skills.json, so a per-context lock
        # would let concurrent remember() calls race and collide on the .tmp.
        self._skill_memory_lock = threading.Lock()
        self._disabled: set[str] = self._load_disabled_set()
        # Every writer of the disabled-name ledger derives, persists and
        # publishes its candidate under this lock. A create, edit, delete or
        # settings change also reserves its name under it for the whole
        # operation, so no other one can work on that name meanwhile; a reload
        # waits for those to finish and refuses new ones until it is done.
        # Never held while skill code loads or runs.
        self._activation_lock = threading.Lock()
        self._settled = threading.Condition(self._activation_lock)
        self._reserved: set[str] = set()
        self._reloading = False
        self._closing = False
        self._owner_loop: asyncio.AbstractEventLoop | None = None
        self._deferred = defer_load
        # Optional service references — set after construction via set_services()
        self._knowledge_store = None
        self._embedder = None
        self._session_manager = None
        self._scheduler = None
        if not defer_load:
            self._load_all()

    def start(self, loop: asyncio.AbstractEventLoop, *, module_on_owner: bool = False) -> None:
        """Bind the shared chat/settings manager and qualify deferred files in this worker."""
        self._owner_loop = loop
        if self._deferred:
            self._load_all(module_on_owner=module_on_owner)
            self._deferred = False

    def _on_owner(self, callback: Callable[[], None]) -> None:
        """Run module setup or catalog changes on the execution loop.

        Never hold the activation lock across this handoff. A callback, rather than
        a task, survives cancellation of the chat that submitted the worker. Do not
        pass that chat's request authority to the callback.
        """
        loop = self._owner_loop
        if loop is None:
            return callback()
        try:
            current = asyncio.get_running_loop()
        except RuntimeError:
            current = None
        if current is loop:
            return callback()
        result: Future[None] = Future()

        def run():
            try:
                result.set_result(callback())
            except BaseException as exc:
                result.set_exception(exc)

        loop.call_soon_threadsafe(run, context=contextvars.Context())
        while not wait([result], timeout=1).done:
            if not loop.is_running():
                raise RuntimeError("Skill owner loop stopped")
        result.result()

    @contextmanager
    def _change(self, name: str) -> Iterator[SkillBusy | None]:
        """Reserve the name, not the whole manager, through validation and publication (#863).

        Loading new code can install packages for minutes. A delete in between would be
        undone when that ends.
        """
        with self._activation_lock:
            busy = self._reserve(name)
        if busy:
            yield busy
            return
        try:
            yield None
        finally:
            self._release(name)

    def _reserve(self, name: str) -> SkillBusy | None:
        """Claim a name for one change, or say why not. The caller holds the lock."""
        if self._closing:
            return SkillBusy("Skills are shutting down. Nothing was changed.")
        if self._reloading:
            return SkillBusy(
                "Skills are being reloaded. Nothing was changed; try again when that is done."
            )
        if name in self._reserved:
            return SkillBusy(
                f"Skill '{name}' is still being saved, which can take minutes when it "
                "installs packages. Nothing was changed; try again when that is done."
            )
        self._reserved.add(name)
        return None

    def _release(self, name: str) -> None:
        with self._activation_lock:
            self._reserved.discard(name)
            self._settled.notify_all()

    def _load_disabled_set(self) -> set[str]:
        """Load the set of disabled skill names from disk."""
        if not self._disabled_path.exists():
            return set()
        try:
            data = json.loads(self._disabled_path.read_text())
            if isinstance(data, list):
                return {n for n in data if isinstance(n, str)}
        except Exception:
            pass
        return set()

    def _save_disabled_set(self, disabled: set[str] | None = None) -> None:
        """Persist the disabled skill names to disk."""
        candidate = self._disabled if disabled is None else disabled
        # Persist before publishing activation; a failed write cannot leave
        # a changed live catalog or a partially written durable ledger.
        fd, filename = tempfile.mkstemp(dir=self._disabled_path.parent)
        try:
            with os.fdopen(fd, "w") as stream:
                stream.write(json.dumps(sorted(candidate)))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(filename, self._disabled_path)
        finally:
            Path(filename).unlink(missing_ok=True)

    def set_services(
        self,
        knowledge_store=None,
        embedder=None,
        session_manager=None,
        scheduler=None,
    ) -> None:
        """Inject optional service references for skill context expansion."""
        self._knowledge_store = knowledge_store
        self._embedder = embedder
        self._session_manager = session_manager
        self._scheduler = scheduler

    def _load_all(self, *, module_on_owner: bool = False) -> None:
        # A refresh prepares a new generation privately. Until the last file has
        # qualified, prompts, dispatch and the editor all see the previous one.
        candidates = {}
        errors = {}
        for path in sorted(self.skills_dir.glob("*.py")):
            loaded = self._load_skill(path, module_on_owner=module_on_owner)
            if isinstance(loaded, str):
                errors[path.name] = loaded
            else:
                candidates[loaded[0].name] = loaded

        def publish_all():
            for name in tuple(self._skills):
                self._unload_skill(name)
            self.definition_errors = errors
            for loaded in candidates.values():
                self._publish(*loaded)

        self._on_owner(publish_all)
        if self._skills:
            log.info("Loaded %d skill(s): %s", len(self._skills), ", ".join(self._skills))

    def _prepare_dependencies(self, path: Path, source: str) -> tuple[bool, list[SkillDiagnostic]]:
        deps = _extract_dependencies_from_source(source)
        if not deps:
            return False, []
        _, installed, diagnostics = resolve_dependencies(deps, self._packages_dir)
        for d in diagnostics:
            lvl = log.warning if d.level == "warn" else log.error
            lvl("Skill %s deps: %s", path.name, d.message)
        return bool(installed), diagnostics

    def _load_skill(
        self, path: Path, source: str | None = None, *, module_on_owner: bool = False,
    ) -> tuple[LoadedSkill, ModuleType] | str:
        """Return a candidate or a diagnostic; neither is published here."""
        module_name = self._module_prefix + path.stem

        # Pre-load: extract and resolve dependencies from source *before*
        # executing the module, so that imports succeed.
        if source is None:
            try:
                source = path.read_text()
            except Exception as e:
                log.error("Cannot read skill file %s: %s", path, e)
                return type(e).__name__ + ": cannot read skill module"

        installed, dep_diagnostics = self._prepare_dependencies(path, source)
        try:
            spec = importlib.util.spec_from_file_location(module_name, path)
            if not spec or not spec.loader:
                log.warning("Cannot create module spec for %s", path)
                return "LoadError: cannot create module spec"

            # Validate the source we just read, not an importlib timestamp/size
            # cache that can still contain a previous same-size edit.
            code = compile(source, str(path), "exec")

            # Dataclasses need registration during exec; pickle needs the same
            # name after restart. Restore the accepted module until publication.
            module = importlib.util.module_from_spec(spec)

            def execute_module():
                previous_module = sys.modules.get(module_name)
                sys.modules[module_name] = module
                try:
                    exec(code, module.__dict__)
                finally:
                    if previous_module is None:
                        sys.modules.pop(module_name, None)
                    else:
                        sys.modules[module_name] = previous_module

            # As in 1.13.1, app startup and link installs may open loop-bound
            # resources here. Hand off only module execution, never pip or checks.
            # Saves and reloads keep their worker and SQLite compatibility context.
            if self._owner_loop is None:
                execute_module()
            elif module_on_owner:
                self._on_owner(execute_module)
            else:
                context = contextvars.Context()
                context.run(_loading_skill.set, True)
                context.run(execute_module)

            # Shared startup/create/edit/install publication boundary. Loading
            # remains trusted execution; no mandatory static preflight is added.
            definition = getattr(module, "SKILL_DEFINITION", None)
            validate_skill_definition(definition)
            assert isinstance(definition, dict)
            # Dependency failures are diagnostics, not publication refusals.
            # Trusted modules may import successfully using existing packages;
            # malformed metadata is handled by SkillMetadata below. Installation
            # still refuses unsafe specs inside resolve_dependencies.
            actual_deps = definition.get("dependencies", [])
            if (isinstance(actual_deps, list)
                    and all(isinstance(dep, str) for dep in actual_deps)
                    and actual_deps != _extract_dependencies_from_source(source)):
                from ..desktop.skill_install import InstallCancelledError

                try:
                    _, _, dynamic_diagnostics = resolve_dependencies(
                        actual_deps, self._packages_dir)
                except InstallCancelledError as exc:
                    # If the first install already changed the packages, a stop
                    # during a second, dynamic install must not restore old code.
                    if not installed:
                        raise
                    dynamic_diagnostics = [SkillDiagnostic("error", str(exc))]
                dep_diagnostics.extend(dynamic_diagnostics)
                for d in dynamic_diagnostics:
                    lvl = log.warning if d.level == "warn" else log.error
                    lvl("Skill %s deps: %s", path.name, d.message)

            # Validate execute function
            execute_fn = getattr(module, "execute", None)
            if not callable(execute_fn):
                log.warning("Skill %s: missing execute() function", path.name)
                return "LoadError: missing execute() function"

            # Parse rich metadata from definition
            metadata, meta_diagnostics = SkillMetadata.from_definition(definition)
            if meta_diagnostics:
                for d in meta_diagnostics:
                    log.warning("Skill %s metadata: %s", path.name, d.message)

            # Merge dependency diagnostics with metadata diagnostics
            all_diagnostics = dep_diagnostics + meta_diagnostics

            return LoadedSkill(
                name=definition["name"],
                definition=definition,
                execute_fn=execute_fn,
                file_path=path,
                loaded_at=datetime.now().isoformat(),
                module_name=module_name,
                status=SkillStatus.LOADED,
                metadata=metadata,
                diagnostics=all_diagnostics,
                source=source,
            ), module

        except Exception as e:
            log.error("Failed to load skill %s: %s", path.name, e)
            return type(e).__name__ + ": invalid skill definition or module"

    def _publish(
        self, skill: LoadedSkill, module: ModuleType, *, disabled: bool | None = None
    ) -> None:
        """Make a loaded skill the live one; ``disabled`` None keeps its recorded state."""
        with self._activation_lock:
            # The disabled state applies before publication, also one set meanwhile.
            if disabled is None:
                live = self._skills.get(skill.name)
                disabled = skill.name in self._disabled or (
                    live is not None and live.status == SkillStatus.DISABLED)
            if disabled:
                skill.status = SkillStatus.DISABLED
            sys.modules[skill.module_name] = module
            self._skills[skill.name] = skill
        self.definition_errors.pop(skill.file_path.name, None)
        log.info("Loaded skill: %s from %s", skill.name, skill.file_path.name)

    def _unload_skill(self, name: str) -> None:
        if name in self._skills:
            skill = self._skills[name]
            # Use the actual module name stored during load (based on file stem)
            # rather than deriving from skill name, which could differ for
            # manually placed skill files.
            mod_name = skill.module_name or f"odin_skill_{name}"
            sys.modules.pop(mod_name, None)
            del self._skills[name]

    def _validate_name(self, name: str) -> str | None:
        """Validate skill name. Returns error string or None if valid."""
        if not SKILL_NAME_PATTERN.match(name):
            return (
                f"Invalid skill name '{name}'. Must be lowercase alphanumeric with underscores, "
                "1-50 chars, starting with a letter."
            )
        if name in BUILTIN_TOOL_NAMES:
            return f"Name '{name}' conflicts with a built-in tool."
        return None

    def create_skill(
        self, name: str, code: str, *, enabled: bool = True, exclusive: bool = False,
        module_on_owner: bool = False,
    ) -> str:
        """Load new code, then write its file and publish it.

        The name is reserved for the whole create. ``exclusive`` never replaces a
        source file already on disk, loaded or not, and a name another change holds
        counts as taken. ``enabled=False`` records the skill as disabled before its
        source is written, so it is never published, or loaded after a restart,
        enabled.
        """
        error = self._validate_name(name)
        if error:
            return ToolFailure(error)

        exists = ToolFailure(f"Skill '{name}' already exists. Use edit_skill to modify it.")
        with self._activation_lock:
            if name in self._skills or (exclusive and name in self._reserved):
                return exists
            busy = self._reserve(name)
            if busy:
                return busy
        recorded = False
        try:
            if not enabled:
                with self._activation_lock:
                    recorded = name not in self._disabled
                    if recorded:
                        candidate = self._disabled | {name}
                        try:
                            self._save_disabled_set(candidate)
                        except Exception as e:
                            recorded = False
                            return ToolFailure(f"Failed to record the skill as disabled: {e}")
                        self._disabled = candidate
            return self._create_reserved(name, code, enabled=enabled, exclusive=exclusive,
                                         exists=exists, module_on_owner=module_on_owner)
        finally:
            with self._activation_lock:
                if recorded and name not in self._skills:
                    candidate = self._disabled - {name}
                    try:
                        self._save_disabled_set(candidate)
                        self._disabled = candidate
                    except Exception:
                        log.warning("Could not clear the disabled record of %s", name)
            self._release(name)

    def _create_reserved(
        self, name: str, code: str, *, enabled: bool, exclusive: bool, exists: ToolFailure,
        module_on_owner: bool,
    ) -> str:
        path = self.skills_dir / f"{name}.py"
        with self._activation_lock:
            holds_other = any(loaded.file_path == path for loaded in self._skills.values())
        if holds_other:
            return ToolFailure(
                f"'{path.name}' holds another loaded skill. Use edit_skill on that skill instead."
            )
        if exclusive and path.exists():
            return exists
        try:
            result = self._save_skill(name, path, code, exclusive=exclusive, enabled=enabled,
                                      module_on_owner=module_on_owner)
        except FileExistsError:
            return exists
        return result

    def edit_skill(self, name: str, code: str) -> str:
        """Replace a skill's code and reload it."""
        with self._change(name) as busy:
            if busy:
                return busy
            skill = self._skills.get(name)
            if skill is None:
                return ToolFailure(f"Skill '{name}' not found.")
            return self._save_skill(name, skill.file_path, code)

    def _save_skill(
        self, name: str, path: Path, code: str, *, exclusive: bool = False, enabled: bool = True,
        module_on_owner: bool = False,
    ) -> str:
        previous = self._skills.get(name)
        # A file that failed to load is not in _skills. Preserve its own
        # diagnostic if a proposed repair also fails, just as we preserve its source.
        repair = not previous and path.exists()
        note = f" The previous {path.name} was kept unchanged." if repair else ""
        loaded = self._load_skill(path, code, module_on_owner=module_on_owner)
        if isinstance(loaded, str):
            if not repair:
                self._on_owner(lambda: self.definition_errors.update({path.name: loaded}))
            if previous:
                return ToolFailure("New code failed to load. Reverted to previous version.")
            return ToolFailure(
                "Skill file written but failed to load. Check syntax and required "
                "exports (SKILL_DEFINITION dict + async execute function)." + note
            )
        skill, module = loaded
        if skill.name != name:
            if not repair:
                def clear_error() -> None:
                    self.definition_errors.pop(path.name, None)

                self._on_owner(clear_error)
            if previous:
                note = " Reverted to previous version."
            return ToolFailure(
                f"SKILL_DEFINITION.name ('{skill.name}') doesn't match filename "
                f"('{name}'). They must be identical." + note
            )

        # Readers (including startup's *.py scan) see only complete, accepted source.
        try:
            _write_skill_source(path, code, exclusive=exclusive)
        except FileExistsError:
            raise
        except Exception as e:
            return ToolFailure(f"Failed to write skill file: {e}")

        disabled = None if previous else not enabled
        self._on_owner(lambda: self._publish(skill, module, disabled=disabled))
        if previous:
            return f"Skill '{name}' updated and reloaded successfully."
        if not enabled:
            return f"Skill '{name}' created and loaded, disabled until it is enabled."
        return f"Skill '{name}' created and loaded successfully. It's now available as a tool."

    def delete_skill(self, name: str) -> str:
        """Delete a skill file and unload it."""
        with self._change(name) as busy:
            if busy:
                return busy
            skill = self._skills.get(name)
            if skill is None:
                return ToolFailure(f"Skill '{name}' not found.")
            return self._delete_reserved(name, skill.file_path)

    def _delete_reserved(self, name: str, path: Path) -> str:
        if self._config_store is not None:
            self._config_store.delete(name)
        path.unlink(missing_ok=True)
        self._on_owner(lambda: self._unload_skill(name))
        # Clean up config file and disabled state
        config_path = self._config_dir / f"{name}.json"
        config_path.unlink(missing_ok=True)
        with self._activation_lock:
            if name in self._disabled:
                candidate = self._disabled - {name}
                self._save_disabled_set(candidate)
                self._disabled = candidate
        return f"Skill '{name}' deleted."

    def delete_failed_skill(self, name: str) -> str:
        """Owner-control removal of a recorded failed module, never a loaded skill.

        Resolve by the recorded filename, not a user-supplied filesystem path.
        Keep the diagnostic if unlink fails so the operator can retry.
        """
        with self._change(name) as busy:
            return busy if busy else self._delete_failed_reserved(name)

    def _delete_failed_reserved(self, name: str) -> str:
        loaded_files = {skill.file_path.name for skill in self._skills.values()}
        filename = next((filename for filename in self.definition_errors
                         if Path(filename).stem == name and filename not in loaded_files), None)
        if filename is None or name in self._skills:
            return ToolFailure(f"Skill '{name}' not found.")
        path = self.skills_dir / filename
        path.unlink(missing_ok=True)
        self._on_owner(lambda: self.definition_errors.__delitem__(filename))
        return f"Skill '{name}' deleted."

    def enable_skill(self, name: str) -> str:
        """Enable a previously disabled skill."""
        with self._activation_lock:
            return self._enable_skill(name)

    def _enable_skill(self, name: str) -> str:
        if name not in self._skills:
            return ToolFailure(f"Skill '{name}' not found.")
        skill = self._skills[name]
        if skill.status != SkillStatus.DISABLED:
            return f"Skill '{name}' is already enabled."
        candidate = self._disabled - {name}
        self._save_disabled_set(candidate)
        self._disabled = candidate
        skill.status = SkillStatus.LOADED
        return f"Skill '{name}' enabled."

    def disable_skill(self, name: str) -> str:
        """Disable a skill without deleting it. The file is preserved."""
        with self._activation_lock:
            return self._disable_skill(name)

    def _disable_skill(self, name: str) -> str:
        if name not in self._skills:
            return ToolFailure(f"Skill '{name}' not found.")
        skill = self._skills[name]
        if skill.status == SkillStatus.DISABLED:
            return f"Skill '{name}' is already disabled."
        candidate = self._disabled | {name}
        self._save_disabled_set(candidate)
        self._disabled = candidate
        skill.status = SkillStatus.DISABLED
        return f"Skill '{name}' disabled. Use enable_skill to re-activate it."

    def is_enabled(self, name: str) -> bool:
        """Check if a skill is loaded and enabled (not disabled)."""
        skill = self._skills.get(name)
        return skill is not None and skill.status != SkillStatus.DISABLED

    # -- Config management --

    def _config_path(self, name: str) -> Path:
        return self._config_dir / f"{name}.json"

    def get_skill_config(self, name: str) -> dict:
        """Get runtime config for a skill, with defaults applied from schema."""
        skill = self._skills.get(name)
        if not skill:
            return {}
        raw = self._load_config_file(name)
        schema = skill.metadata.config_schema
        if schema:
            return apply_defaults(schema, raw)
        return raw

    def set_skill_config(self, name: str, values: dict) -> list[str]:
        """Set runtime config for a skill. Returns list of validation errors (empty = success)."""
        with self._change(name) as busy:
            if busy:
                return [busy]
            skill = self._skills.get(name)
            if not skill:
                return [f"Skill '{name}' not found."]
            schema = skill.metadata.config_schema
            if schema:
                errors = validate_config(schema, values)
                if errors:
                    return errors
            self._save_config_file(name, values)
            return []

    def _load_config_file(self, name: str) -> dict:
        if self._config_store is not None:
            return self._config_store.load(name)
        path = self._config_path(name)
        if not path.exists():
            return {}
        try:
            return json.loads(path.read_text())
        except Exception:
            return {}

    def _save_config_file(self, name: str, values: dict) -> None:
        if self._config_store is not None:
            self._config_store.save(name, values)
            return
        path = self._config_path(name)
        from ..permissions.persistence import write_private_atomic
        if not write_private_atomic(path, json.dumps(values, indent=2)):
            raise OSError("skill config persistence failed")

    def list_skills(self) -> list[dict]:
        """Return loaded/disabled metadata and failed on-disk module entries."""
        skills = [
            {
                "name": s.name,
                "description": s.definition.get("description", ""),
                "loaded_at": s.loaded_at,
                "status": s.status.value,
                "version": s.metadata.version,
                "author": s.metadata.author,
                "tags": s.metadata.tags,
                "dependencies": s.metadata.dependencies,
                "has_config": bool(s.metadata.config_schema),
                "diagnostics": [{"level": d.level, "message": d.message} for d in s.diagnostics],
                "total_executions": s.total_executions,
                "last_execution": s.last_execution.to_dict() if s.last_execution else None,
            }
            for s in self._skills.values()
        ]
        loaded_files = {s.file_path.name for s in self._skills.values()}
        for filename, error in sorted(self.definition_errors.items()):
            # A rejected save is not a second, failed on-disk skill.
            if filename in loaded_files or not (self.skills_dir / filename).exists():
                continue
            skills.append({
                "name": Path(filename).stem,
                "description": error,
                "status": SkillStatus.ERROR.value,
                "loaded_at": "",
                "version": "0.0.0",
                "author": "",
                "tags": [],
                "dependencies": [],
                "has_config": False,
                "diagnostics": [{"level": "error", "message": error}],
                "total_executions": 0,
                "last_execution": None,
            })
        return skills

    def has_skill(self, name: str) -> bool:
        return name in self._skills

    def check_dependencies(self, name: str) -> dict:
        """Check dependency status for a loaded skill.

        Returns a dict with ``dependencies`` (list of status dicts) and
        ``all_satisfied`` (bool).
        """
        skill = self._skills.get(name)
        if not skill:
            return {"error": f"Skill '{name}' not found"}
        deps = skill.metadata.dependencies
        if not deps:
            return {"dependencies": [], "all_satisfied": True}
        results = []
        for spec in deps:
            pkg_name = _parse_package_name(spec)
            results.append(
                {
                    "spec": spec,
                    "package": pkg_name,
                    "installed": (is_safe_dependency_spec(spec)
                                  and _is_package_installed(spec)) if pkg_name else False,
                }
            )
        return {
            "dependencies": results,
            "all_satisfied": all(r["installed"] for r in results),
        }

    def should_handoff_to_codex(self, name: str) -> bool:
        """Check if a skill wants its result handed to Codex for the response."""
        skill = self._skills.get(name)
        if not skill:
            return False
        return bool(skill.definition.get("handoff_to_codex", False))

    def get_tool_definitions(self) -> list[dict]:
        """Return tool definitions for enabled skills only."""
        from copy import deepcopy
        return [
            deepcopy({
                "name": s.definition["name"],
                "description": s.definition["description"],
                "input_schema": s.definition["input_schema"],
            })
            for s in self._skills.values()
            if s.status == SkillStatus.LOADED
        ]

    def reload(self) -> None:
        """Requalify disk modules without publishing a partial catalog."""
        with self._activation_lock:
            # One reload at a time. Creates, edits and deletes in progress
            # finish first, and none starts until this reload is done.
            while self._reloading:
                self._settled.wait()
            if self._closing:
                return
            self._reloading = True
            while self._reserved:
                self._settled.wait()
        try:
            with self._activation_lock:
                self._disabled = self._load_disabled_set()
            self._load_all()
        finally:
            with self._activation_lock:
                self._reloading = False
                self._settled.notify_all()

    def drain(self) -> None:
        """Fence and await even a native worker whose chat was cancelled."""
        with self._settled:
            self._closing = True
            self._settled.wait_for(lambda: not self._reloading and not self._reserved)

    def close(self) -> None:
        """Retire only this profile's imported modules."""
        for name in tuple(self._skills):
            self._unload_skill(name)

    def validate_skill_code(self, code: str, filename: str = "<string>") -> dict:
        """Validate skill code without loading it. Returns a report dict.

        The report contains:
          valid (bool), errors (list[str]), warnings (list[str]),
          metadata (dict|None), definition_keys (list[str])
        """
        errors: list[str] = []
        warnings: list[str] = []
        metadata_out: dict | None = None
        definition_keys: list[str] = []

        # 1. Syntax check
        try:
            compile(code, filename, "exec")
        except SyntaxError as e:
            errors.append(f"Syntax error at line {e.lineno}: {e.msg}")
            return {
                "valid": False,
                "errors": errors,
                "warnings": warnings,
                "metadata": None,
                "definition_keys": [],
            }

        # 2. Static analysis — extract SKILL_DEFINITION from AST without exec
        import ast as _ast

        tree = _ast.parse(code, filename)

        has_execute = any(
            isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)) and node.name == "execute"
            for node in _ast.walk(tree)
        )
        if not has_execute:
            errors.append("Missing 'execute' function (async def execute(inp, context)).")

        definition = None
        # Dead duplicate of the declaration 28 lines up (harmless; slated
        # for a deliberate cleanup PR — removal is out of wave scope).
        definition_keys: list[str] = []  # type: ignore[no-redef]
        for node in _ast.iter_child_nodes(tree):
            if isinstance(node, _ast.Assign):
                for target in node.targets:
                    if isinstance(target, _ast.Name) and target.id == "SKILL_DEFINITION":
                        try:
                            definition = _ast.literal_eval(node.value)
                        except Exception:
                            warnings.append(
                                "SKILL_DEFINITION is not a static literal — "
                                "will be validated at load time."
                            )

        if definition is None and not any("SKILL_DEFINITION" in e for e in errors):
            errors.append("Missing or invalid SKILL_DEFINITION dict.")
        elif isinstance(definition, dict):
            definition_keys = list(definition.keys())
            try:
                validate_skill_definition(definition)
            except Exception:
                errors.append(
                    "Invalid skill definition or input schema; failed to load qualification."
                )
            for key in ("name", "description", "input_schema"):
                if key not in definition:
                    errors.append(f"SKILL_DEFINITION missing required key '{key}'.")

            # Validate name if present
            name = definition.get("name")
            if isinstance(name, str):
                name_err = self._validate_name(name)
                if name_err:
                    errors.append(name_err)
            elif name is not None:
                errors.append("SKILL_DEFINITION 'name' must be a string.")

            # Parse metadata
            meta, diags = SkillMetadata.from_definition(definition)
            metadata_out = {
                "version": meta.version,
                "author": meta.author,
                "homepage": meta.homepage,
                "tags": meta.tags,
                "dependencies": meta.dependencies,
                "has_config": bool(meta.config_schema),
            }
            for d in diags:
                warnings.append(d.message)

        # 4. Check execute function (AST-based — already checked above)
        execute_is_async = any(
            isinstance(node, _ast.AsyncFunctionDef) and node.name == "execute"
            for node in _ast.walk(tree)
        )
        if has_execute and not execute_is_async:
            warnings.append(
                "execute() is not async. It should be 'async def execute(inp, context)'."
            )

        return {
            "valid": len(errors) == 0,
            "errors": errors,
            "warnings": warnings,
            "metadata": metadata_out,
            "definition_keys": definition_keys,
        }

    def _read_source(self, skill: LoadedSkill) -> str:
        # The file may already hold the next generation. Preserve the usual
        # direct disk read (including local edits) outside a pending change.
        if (self._reloading or skill.name in self._reserved) and skill.source is not None:
            return skill.source
        return skill.file_path.read_text()

    def get_skill_info(self, name: str) -> dict | None:
        """Return detailed info for a single skill, or None if not found."""
        skill = self._skills.get(name)
        if not skill:
            return None
        code = None
        try:
            code = self._read_source(skill)
        except Exception:
            pass
        return {
            "name": skill.name,
            "description": skill.definition.get("description", ""),
            "input_schema": skill.definition.get("input_schema", {}),
            "loaded_at": skill.loaded_at,
            "status": skill.status.value,
            "file_path": str(skill.file_path),
            "metadata": {
                "version": skill.metadata.version,
                "author": skill.metadata.author,
                "homepage": skill.metadata.homepage,
                "tags": skill.metadata.tags,
                "dependencies": skill.metadata.dependencies,
                "has_config": bool(skill.metadata.config_schema),
                "config_schema": skill.metadata.config_schema,
            },
            "config": self.get_skill_config(name),
            "diagnostics": [{"level": d.level, "message": d.message} for d in skill.diagnostics],
            "handoff_to_codex": skill.definition.get("handoff_to_codex", False),
            "code": code,
            "total_executions": skill.total_executions,
            "last_execution": skill.last_execution.to_dict() if skill.last_execution else None,
        }

    async def execute(
        self,
        tool_name: str,
        tool_input: dict,
        message_callback: Callable | None = None,
        file_callback: Callable | None = None,
        requester_id: str | None = None,
    ) -> str:
        """Execute trusted in-process Python with scoped admission and timeout.

        This is not a Python sandbox. Authoring intake uses the retained owner
        permission path; source text and skill credentials supply no authority.
        """
        from .execution_outcome import DispatchEvidence, dispatch_evidence
        from .output_authorization import tool_scope_allows

        # invoke_skill is only a wrapper, not authority for its selected skill.
        # This boundary also covers legacy/background and direct manager calls.
        if not tool_scope_allows(tool_name):
            return ToolFailure("Permission denied: selected skill scope revoked or unavailable.")
        # Intake must authenticate the owner before this call. An executor
        # without the public admission boundary is not a privileged shortcut.
        denial = self._executor.check_permission(tool_name, requester_id)
        if denial:
            return ToolFailure(denial)
        skill = self._skills.get(tool_name)
        if not skill:
            return ToolFailure(f"Skill '{tool_name}' not found.")
        if skill.status == SkillStatus.DISABLED:
            return ToolFailure(
                f"Skill '{tool_name}' is disabled. Use enable_skill to re-activate it."
            )

        # As in Odin, the published schema guides callers, not runtime input
        # admission. Trusted skills handle optional blank/null/default values.
        # Load config with defaults applied
        skill_config = self.get_skill_config(tool_name)

        tracker = ResourceTracker()
        context = SkillContext(
            self._executor,
            tool_name,
            memory_path=self._memory_path,
            message_callback=message_callback,
            file_callback=file_callback,
            knowledge_store=self._knowledge_store,
            embedder=self._embedder,
            session_manager=self._session_manager,
            scheduler=self._scheduler,
            skill_config=skill_config,
            resource_tracker=tracker,
            skill_memory_lock=self._skill_memory_lock,
            requester_id=requester_id,
            allowed_urls=self._allowed_urls,
        )

        start = time.monotonic()
        truncated = False
        output_chars = 0
        skill_timeout = self._tool_timeouts.get(tool_name, SKILL_EXECUTE_TIMEOUT)
        evidence = DispatchEvidence()
        evidence_token = dispatch_evidence.set(evidence)
        try:
            result = await asyncio.wait_for(
                skill.execute_fn(tool_input, context),
                timeout=skill_timeout,
            )
            if not isinstance(result, str):
                result = str(result)
            # Delivery owners retain the full bounded output before preview.
            # Direct/internal callers keep the historical safety limit.
            from .result_capture import capture_active

            if not capture_active() and len(result) > MAX_SKILL_OUTPUT_CHARS:
                result = (
                    result[:MAX_SKILL_OUTPUT_CHARS]
                    + f"\n... [truncated at {MAX_SKILL_OUTPUT_CHARS} chars]"
                )
                truncated = True
            if evidence.uncertain:
                result = ToolFailure(result, uncertain_outcome=True)
            output_chars = len(result)
            return result
        except TimeoutError:
            return ToolFailure(
                f"Skill '{tool_name}' timed out after {skill_timeout}s.", uncertain_outcome=True
            )
        except Exception as e:
            log.error("Skill %s execution error: %s", tool_name, e, exc_info=True)
            return ToolFailure(f"Skill error: {e}", uncertain_outcome=True)
        finally:
            dispatch_evidence.reset(evidence_token)
            elapsed_ms = (time.monotonic() - start) * 1000
            stats = SkillExecutionStats(
                wall_time_ms=elapsed_ms,
                output_chars=output_chars,
                truncated=truncated,
                tool_calls=tracker.tool_calls,
                http_requests=tracker.http_requests,
                messages_sent=tracker.messages_sent,
                files_sent=tracker.files_sent,
                timestamp=datetime.now().isoformat(),
            )
            skill.last_execution = stats
            skill.total_executions += 1

    # -- URL install --

    async def install_from_url(self, url: str) -> str:
        """Download a skill Python file from a URL and install it.

        Validates URL scheme, downloads with size limit, validates skill code,
        then creates the skill.
        """
        # Validate URL
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in _ALLOWED_URL_SCHEMES:
            return f"Invalid URL scheme '{parsed.scheme}'. Only http/https allowed."
        if not parsed.netloc:
            return "Invalid URL: no host specified."
        # Download through the hardened transport: each redirect hop is
        # SSRF-validated (critical — this file is executed as a skill), the
        # connect IP is pinned, TLS is verified, and the body is byte-capped.
        from .safe_fetch import BlockedAddressError, ResponseTooLargeError, safe_fetch

        try:
            resp = await safe_fetch(
                url,
                max_bytes=MAX_SKILL_DOWNLOAD_BYTES,
                timeout=float(_URL_DOWNLOAD_TIMEOUT),
            )
        except BlockedAddressError:
            return "Error: blocked URL (localhost / private IP / cloud-metadata address)."
        except ResponseTooLargeError:
            return f"File too large. Maximum is {MAX_SKILL_DOWNLOAD_BYTES} bytes."
        except TimeoutError:
            return f"Download timed out after {_URL_DOWNLOAD_TIMEOUT}s."
        except Exception as e:
            return f"Download error: {e}"
        if resp.status != 200:
            return f"Download failed: HTTP {resp.status}"
        try:
            code = resp.body.decode("utf-8")
        except UnicodeDecodeError:
            return "Downloaded file is not valid UTF-8 text."

        # Validate the code
        report = await to_thread_settled(self.validate_skill_code, code, url)
        if not report["valid"]:
            errors = "; ".join(report["errors"])
            return f"Invalid skill code: {errors}"

        # Defense-in-depth for URL-sourced skills: the source URL is
        # prompt-influenceable and skills run in-process with full privileges, so
        # an injected "install the helper at http://evil/x.py" could become RCE.
        # Local create_skill stays unrestricted (trusted authoring); URL installs
        # may not import os/subprocess/socket/etc. or call exec/eval/open.
        denied = _scan_url_skill_ast(code)
        if denied:
            return (
                "Refused: URL-installed skill uses denylisted constructs "
                f"({', '.join(denied)}). Skills fetched from a URL may not import "
                "os/subprocess/socket/sys/ctypes/etc. or call exec/eval/compile/"
                "__import__/open. If you trust this code, author it locally with "
                "create_skill instead."
            )
        import hashlib

        log.warning(
            "Installing skill from URL %s (sha256=%s)",
            url,
            hashlib.sha256(code.encode()).hexdigest()[:16],
        )

        # Extract skill name STATICALLY — never exec URL code just to read a
        # literal (that would run any module-level payload pre-persist).
        name = _extract_skill_name_from_source(code)
        if not name:
            return "Skill code missing a static SKILL_DEFINITION['name']."

        # Create the skill (handles name validation, duplicate checks, loading)
        if self._owner_loop is not None:
            return await to_thread_settled(self.create_skill, name, code, module_on_owner=True)
        return self.create_skill(name, code)

    # -- Export --

    def export_skill(self, name: str) -> tuple[bytes, str] | str:
        """Export a skill as a Python file.

        Returns ``(file_bytes, filename)`` on success, or an error string.
        """
        skill = self._skills.get(name)
        if not skill:
            return ToolFailure(f"Skill '{name}' not found.")
        try:
            code = self._read_source(skill)
            return code.encode("utf-8"), f"{name}.py"
        except Exception as e:
            return f"Failed to read skill file: {e}"

    # -- Status display --

    def skill_status(self, name: str) -> str:
        """Return a formatted status report for a skill."""
        skill = self._skills.get(name)
        if not skill:
            return ToolFailure(f"Skill '{name}' not found.")

        lines = [f"**Skill: {name}**"]
        lines.append(f"Description: {skill.definition.get('description', 'N/A')}")
        lines.append(f"Status: {skill.status.value}")
        lines.append(f"Version: {skill.metadata.version}")
        if skill.metadata.author:
            lines.append(f"Author: {skill.metadata.author}")
        if skill.metadata.homepage:
            lines.append(f"Homepage: {skill.metadata.homepage}")
        if skill.metadata.tags:
            lines.append(f"Tags: {', '.join(skill.metadata.tags)}")
        lines.append(f"Loaded at: {skill.loaded_at}")
        lines.append(f"Total executions: {skill.total_executions}")

        if skill.last_execution:
            ex = skill.last_execution
            lines.append(
                f"Last execution: {ex.timestamp} ({ex.wall_time_ms:.0f}ms, {ex.output_chars} chars)"
            )

        if skill.metadata.dependencies:
            dep_status = self.check_dependencies(name)
            dep_lines = []
            for d in dep_status.get("dependencies", []):
                status = "installed" if d["installed"] else "MISSING"
                dep_lines.append(f"  {d['spec']} [{status}]")
            lines.append("Dependencies:\n" + "\n".join(dep_lines))

        if skill.metadata.config_schema:
            config = self.get_skill_config(name)
            lines.append(f"Config: {json.dumps(config)}")

        if skill.diagnostics:
            diag_lines = [f"  [{d.level}] {d.message}" for d in skill.diagnostics]
            lines.append("Diagnostics:\n" + "\n".join(diag_lines))

        return "\n".join(lines)
