"""Profile-owned MCP management over the retained supervised control plane.

Composition: construct once, register METHODS with ManagementService, await
start() before advertising management, and await close() during quiescence.
Use get_tool_definitions/has_tool and on_catalog_changed for the model catalog.
Part B calls execute with its *trusted* current dispatch identity; this module
does not interpret MCP instructions, tool arguments or credentials as authority,
deliver results, replay calls, or grant foreground computer consent.

Credentials use the existing profile secret paths. Containers are JSON in the
keyring at mcp.servers.<name>.headers/env, not plaintext config. Endpoint secrets
use mcp.servers.<name>.url; the saved URL is credential-free recognition data.
Profile-local mcp-credentials/<name>.json records only credential field presence.
Unmarked servers also bypass the keyring. Older keyring-only credentials are
retained, never inferred or deleted: mcp.reconnect explicitly imports
their presence once unlocked. Status exposes this migration boundary.
Only the section controls write these containers. Generic secrets.set is not a
container-JSON API. prepare_settings is the reload composition seam: adoption is
await-free, retirement/reconciliation must subsequently be drained by finish().
"""
from __future__ import annotations

import asyncio
import copy
import json
import re
from urllib.parse import urlsplit, urlunsplit

from pydantic import ValidationError

from ..config.persistence import (
    DELETE_CONFIG_PATH,
    _config_file_lock,
    _has_placeholder,
    _patch_config_paths,
    _placeholder_still_accurate,
    keep_placeholders,
    resolve_submitted,
)
from ..config.schema import MCPConfig, MCPServerConfig
from ..permissions.persistence import write_private_atomic
from ..tools.mcp.errors import MCPConfigError
from ..tools.mcp.manager import MCPManager, scrub_url_display, validate_server_config
from ..tools.mcp.outcomes import OUTCOME_FAILED, MCPToolOutcome
from .management import MethodError
from .secrets import SecretStoreError, secret_call
from .settings import address_in_file, as_saved

METHODS = frozenset({
    "mcp.list", "mcp.status", "mcp.tools", "mcp.save", "mcp.set_enabled",
    "mcp.delete", "mcp.reconnect", "mcp.refresh_tools", "mcp.set_global_enabled",
    "mcp.set_limits", "mcp.cancel_start",
})
READ_METHODS = frozenset({"mcp.list", "mcp.status", "mcp.tools"})
_PUBLIC_FIELDS = frozenset(MCPServerConfig.model_fields) - {"headers", "env"}
_LIMIT_FIELDS = {"max_published_tools_per_server", "max_published_tools_global"}
_CREDENTIAL_FIELDS = ("headers", "env", "url")


def _secret_path(name, field):
    return f"mcp.servers.{name}.{field}"


def _public_url(value):
    parts = urlsplit(value)
    return urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1], parts.path, "", ""))


def _mapping(value):
    if not isinstance(value, dict) or any(
        not isinstance(key, str) or not key or any(c in key for c in "\r\n\0")
        or not isinstance(item, str) or "\0" in item
        or re.fullmatch(r"(?:\[REDACTED\])+|[•*]{4,}", item)
        for key, item in value.items()
    ):
        raise MethodError("bad_request", "Invalid MCP credential mapping or redaction mask")
    # Same private-store bound applies to an entire container, not each leaf.
    if len(json.dumps(value).encode()) > 65536:
        raise MethodError("bad_request", "MCP credential mapping exceeds keyring bounds")
    return copy.deepcopy(value)


class MCPDispatchBinding:
    """Requests' and agents' MCP manager when the runtime supplies none.

    The packaged core composes requests before management builds the MCP
    service, so the runner and agents hold this binding and management binds it
    to the service's manager. Unbound, it has no tools, exactly like no manager.
    """

    def __init__(self):
        self.target = None

    def bind(self, manager):
        if self.target is not None and self.target is not manager:
            raise RuntimeError("MCP dispatch is already bound to another manager")
        self.target = manager

    def has_tool(self, published_name):
        target = self.target
        return target is not None and target.has_tool(published_name)

    def tool_source(self, published_name):
        target = self.target
        return target.tool_source(published_name) if target is not None else None

    async def execute(self, published_name, arguments):
        target = self.target
        if target is None:
            raise RuntimeError("MCP dispatch is not bound")
        return await target.execute(published_name, arguments)


class MCPService:
    METHODS = METHODS
    READ_METHODS = READ_METHODS

    def __init__(self, settings, *, permissions=None, manager=None, on_catalog_changed=None,
                 reserved_names_provider=None):
        self.settings = settings
        self.permissions = permissions
        self._reserved_names_provider = reserved_names_provider or (lambda: set())
        self._effective_limits = settings.config.mcp.model_copy(deep=True)
        self.manager = manager or MCPManager(
            on_catalog_changed=on_catalog_changed,
            max_published_tools_per_server_provider=(
                lambda: self._effective_limits.max_published_tools_per_server
            ),
            max_published_tools_global_provider=(
                lambda: self._effective_limits.max_published_tools_global
            ),
            reserved_names_provider=reserved_names_provider,
        )
        if manager is not None and on_catalog_changed is not None:
            manager.set_on_catalog_changed(on_catalog_changed)
        self._lock = asyncio.Lock()
        self._close_lock = asyncio.Lock()
        self._close_attempted = False
        self._close_error = None
        self._started = False
        self._closed = False
        self._startup_error = ""
        self._unavailable = {}

    def _marker_path(self, name):
        self._name({"name": name})
        return self.settings.paths.data_dir / "mcp-credentials" / f"{name}.json"

    def _credential_fields(self, name):
        """None means no recorded credentials; legacy vault import is explicit."""
        try:
            raw = self._marker_path(name).read_text()
        except FileNotFoundError:
            return None
        marker = json.loads(raw)
        fields = marker.get("fields") if isinstance(marker, dict) else None
        if (marker != {"version": 1, "fields": fields} or not isinstance(fields, list)
                or any(field not in _CREDENTIAL_FIELDS for field in fields)
                or len(set(fields)) != len(fields)):
            raise ValueError("invalid MCP credential marker")
        return set(fields)

    def _write_marker(self, name, fields):
        # Only presence is public; credential values stay in the keyring.
        if not write_private_atomic(self._marker_path(name), json.dumps({
            "version": 1, "fields": sorted(fields),
        })):
            self.settings.secrets.durability_degraded = True
            raise OSError("MCP credential marker durability is unproven")

    def _hydrate_server(self, name, row, *, migrate=False):
        value = row.model_dump()
        if value["headers"] or value["env"]:
            raise ValueError("plaintext MCP credentials require explicit migration")
        if value["url"] and _public_url(value["url"]) != value["url"]:
            raise ValueError("plaintext MCP endpoint credentials")
        fields = self._credential_fields(name)
        if migrate:
            fields = set(_CREDENTIAL_FIELDS)
        elif fields is None:
            # Fresh public configuration must not unlock or probe a vault.
            # Legacy credentials remain untouched until explicit migration.
            fields = set()
        present = set()
        for field in _CREDENTIAL_FIELDS:
            if field not in fields:
                continue
            stored = self.settings.secrets.get(_secret_path(name, field))
            if stored is None:
                if not migrate:
                    raise ValueError("marked MCP credential is missing")
                continue
            present.add(field)
            if field == "url":
                stored = resolve_submitted(stored)  # kept as typed, like the file's part
                if stored == value["url"] or _public_url(stored) != value["url"]:
                    raise ValueError("MCP endpoint keyring binding changed")
                value[field] = stored
            else:
                value[field] = _mapping(json.loads(stored))
        if migrate:
            self._write_marker(name, present)
        return value

    def _hydrate(self, config):
        servers, unavailable = {}, {}
        for name, row in config.mcp.servers.items():
            try:
                servers[name] = self._hydrate_server(name, row)
            except SecretStoreError:
                unavailable[name] = (
                    "MCP credentials are unavailable: profile keyring is unavailable or locked"
                )
            except Exception:
                unavailable[name] = (
                    "MCP configuration or credential marker is unavailable; "
                    "explicit migration may be required"
                )
        return servers, unavailable

    async def start(self, *, wait_for_first_attempt=False):
        """Configured startup; probes stay bounded and supervisor-owned."""
        async with self._lock:
            if self._closed:
                raise MethodError("capability_unavailable", "MCP service is closed")
            if self._started:
                return
            servers, self._unavailable = await secret_call(self._hydrate, self.settings.config)
            if self._closed:
                raise MethodError("capability_unavailable", "MCP service is closed")
            await self.manager.load_desired_state(
                enabled=self.settings.config.mcp.enabled, servers=servers,
                wait_for_first_attempt=wait_for_first_attempt,
            )
            self._effective_limits = self.settings.config.mcp.model_copy(deep=True)
            await self.manager.start(wait_for_first_attempt=wait_for_first_attempt)
            self._started = True
            self._startup_error = ""

    async def close(self):
        # Fence before awaiting the service lock or an in-flight management op.
        self._closed = True
        # Engine producer quiescence and later management owner traversal share
        # this original barrier. A failed/cancelled shutdown is not a new attempt
        # on traversal: retain its failure rather than retrying for better proof.
        async with self._close_lock:
            if self._close_attempted:
                if self._close_error is not None:
                    raise self._close_error
                return
            self._close_attempted = True
            try:
                await self.manager.shutdown()
            except BaseException as error:
                self._close_error = error
                raise

    shutdown = close

    def get_tool_definitions(self):
        if self._closed:
            return []
        reserved = self._reserved_names_provider()
        return [row for row in self.manager.get_tool_definitions() if row["name"] not in reserved]

    def has_tool(self, name):
        return (not self._closed and name not in self._reserved_names_provider()
                and self.manager.has_tool(name))

    def set_on_catalog_changed(self, callback):
        self.manager.set_on_catalog_changed(callback)

    async def execute(self, name, tool_input, *, owner_id):
        """Part-B dispatch seam. Never promote server text to a caller identity.

        The request owner context must already be installed by the trusted
        dispatcher. This retains typed media/outcome/provenance and NEVER retries.
        Non-owner/background admission belongs to Part B, not server credentials.
        """
        if self.permissions is None or not self.permissions.is_owner(owner_id):
            return MCPToolOutcome(
                status=OUTCOME_FAILED, text="MCP caller authority is unavailable",
                server="", tool=name,
            )
        if name in self._reserved_names_provider():
            return MCPToolOutcome(
                status=OUTCOME_FAILED, text="MCP tool name is reserved", server="", tool=name,
            )
        return await self.manager.execute(name, tool_input)

    def _status(self):
        status = self.manager.get_status()
        for row in status["servers"]:
            try:
                if self._credential_fields(row["name"]) is None:
                    row["credential_migration"] = (
                        "No stored credentials recorded; legacy keyring-only credentials "
                        "require explicit mcp.reconnect with an unlocked keyring before use"
                    )
            except Exception:
                row["credential_migration"] = "Credential marker is unavailable"
        for name, reason in self._unavailable.items():
            row = self.settings.config.mcp.servers.get(name)
            if row is not None:
                status["servers"].append({
                    "name": name, "transport": row.transport, "enabled": row.enabled,
                    "state": "unavailable", "last_error": reason, "blocked_reason": reason,
                    "discovered_count": 0, "published_count": 0, "excluded_count": 0,
                    "published_tools": [], "original_tools": [], "header_keys": [],
                    "env_keys": [], "url_display": None,
                })
        status["server_count"] = len(status["servers"])
        status["enabled_server_count"] = sum(row["enabled"] for row in status["servers"])
        status.update(started=self._started and not self._closed, closed=self._closed,
                      startup_error=self._startup_error, revision=self.settings.revision)
        status["configured_server_count"] = len(self.settings.config.mcp.servers)
        status["configured_servers"] = list(self.settings.config.mcp.servers)
        return status

    def _name(self, params):
        name = params.get("name")
        # This also makes existing profile secret paths unambiguous.
        try:
            if not isinstance(name, str):
                raise MCPConfigError("invalid name")
            validate_server_config(name, {"transport": "stdio", "command": "configured"})
        except MCPConfigError:
            raise MethodError("bad_request", "Invalid MCP server name") from None
        return name

    def _check_revision(self, params):
        self.settings._check_revision(params.get("expected_revision"))

    async def handle(self, method, params):
        if method not in METHODS:
            raise MethodError("not_found", "Unknown MCP method")
        if not isinstance(params, dict):
            raise MethodError("bad_request", "params must be an object")
        async with self._lock:
            if method in {"mcp.list", "mcp.status"}:
                if params:
                    raise MethodError("bad_request", "MCP status accepts no parameters")
                return self._status()
            if self._closed:
                raise MethodError("capability_unavailable", "MCP service is closed")
            if method == "mcp.cancel_start":
                # Only the observed attempt is in scope. This is a journalled
                # runtime command, not a settings edit or a persistent disable.
                startup_id = params.get("startup_id")
                if (set(params) != {"name", "startup_id"} or not isinstance(startup_id, str)
                        or not startup_id.strip() or len(startup_id) > 128):
                    raise MethodError("bad_request", "Cancel requires a server and startup ID")
                name = self._name(params)
                self._require_server(name)
                if not await self.manager.cancel_start(name, startup_id):
                    raise MethodError(
                        "stale_binding", "This MCP start is no longer active", "stale_binding",
                    )
                return self._as_in_file(self._status())
            if method == "mcp.tools":
                if set(params) != {"name"}:
                    raise MethodError("bad_request", "MCP tools requires name")
                name = self._name(params)
                self._require_server(name)
                return {"name": name, "tools": self.manager.server_tools(name)}
            # Share the settings transaction gate while settled vault workers
            # yield. Runtime publication still belongs to this event loop.
            async with self.settings._async_lock:
                if self.settings._transaction_active:
                    raise MethodError(
                        "stale_binding", "Settings transaction is in progress", "stale_binding",
                    )
                self.settings._transaction_active = True
                try:
                    return self._as_in_file(await self._handle_write(method, params))
                finally:
                    self.settings._transaction_active = False

    def _in_file(self):
        """Every server's row as the settings file spells it."""
        rows = self.settings.in_file("mcp.servers")
        return {name: row for name, row in rows.items() if isinstance(row, dict)} if isinstance(
            rows, dict) else {}

    def _as_in_file(self, answer):
        """This answer is kept on disk: an address has its ``${VAR}`` in it, not the value."""
        shown = [row for row in answer.get("servers", ()) if row.get("url_display")]
        saved = self._in_file() if shown else {}
        for row in shown:
            url = str(saved.get(row["name"], {}).get("url") or "")
            if _has_placeholder(url):
                row["url_display"] = scrub_url_display(url)
        return answer

    async def _handle_write(self, method, params):
        self._check_revision(params)
        if method in {"mcp.reconnect", "mcp.refresh_tools"}:
            if set(params) - {"name", "expected_revision"}:
                raise MethodError("bad_request", "Unexpected MCP operation field")
            name = self._name(params)
            if name not in self.settings.config.mcp.servers:
                raise MethodError("not_found", "MCP server not found")
            if method == "mcp.reconnect":
                try:
                    unmarked = self._credential_fields(name) is None
                    if name in self._unavailable or unmarked:
                        # Explicit reconnect is the legacy import boundary,
                        # even for a public-only server already adopted at boot.
                        row = await secret_call(
                            self._hydrate_server,
                            name, self.settings.config.mcp.servers[name], migrate=unmarked,
                        )
                    else:
                        row = None
                except SecretStoreError:
                    raise MethodError("capability_unavailable", self._unavailable.get(
                        name, "MCP reconnect requires an available, unlocked profile keyring",
                    )) from None
                except Exception:
                    raise MethodError(
                        "capability_unavailable",
                        "MCP configuration, credential migration or marker "
                        "persistence is unavailable",
                    ) from None
                if self._closed:
                    raise MethodError("capability_unavailable", "MCP service is closed")
                if row is not None:
                    servers = self.manager.desired_servers()
                    changed = servers.get(name) != row
                    transition = self.manager.stage_desired_state(
                        enabled=self.settings.config.mcp.enabled,
                        servers=servers | {name: row},
                    )
                    self._unavailable.pop(name, None)
                    await self._finish(transition)
                    if changed:
                        return self._status()
            self._require_server(name)
            if not self._started:
                raise MethodError(
                    "capability_unavailable", "MCP startup requires a usable keyring",
                )
            if method == "mcp.reconnect":
                await self.manager.reconnect_server(name, wait_for_first_attempt=False)
            else:
                await self.manager.refresh_server_tools(name)
            return self._status()
        return await self._mutate(method, params)

    async def _finish(self, transition):
        # Drain retirement before returning, but leave connection and discovery
        # with the supervisor. IPC holds Core's serial lock through this call;
        # waiting for a first answer here would also block status and Cancel.
        await self.manager.finish_desired_state(transition, wait_for_first_attempt=False)

    def _require_server(self, name):
        if name not in self.settings.config.mcp.servers:
            raise MethodError("not_found", "MCP server not found")
        if name not in self.manager.server_names:
            raise MethodError("capability_unavailable", self._unavailable.get(
                name, "MCP server is not adopted",
            ))

    async def _mutate(self, method, params):
        desired = self.settings.config.model_copy(deep=True)
        vault = {}
        marker_fields = None
        marker_name = None
        unavailable = self._unavailable.copy()
        path = ("mcp",)
        typed, spelled_out = {}, None
        # A keyring relock cannot prevent revocation of already-adopted servers.
        revoke_unstarted = (not self._started and method == "mcp.set_global_enabled"
                            and params.get("enabled") is False)
        if revoke_unstarted:
            # No adopted transports or tools exist. Disabling desired startup
            # needs no credential read. Do not mark this partial state started.
            runtime = {}
        else:
            if self._started:
                runtime = self.manager.desired_servers()
            else:
                runtime, unavailable = await secret_call(self._hydrate, self.settings.config)
        if method == "mcp.set_global_enabled":
            if (set(params) - {"enabled", "expected_revision"}
                    or type(params.get("enabled")) is not bool):
                raise MethodError("bad_request", "enabled must be a boolean")
            desired.mcp.enabled = params["enabled"]
            path = ("mcp", "enabled")
        elif method == "mcp.set_limits":
            values = {key: params[key] for key in _LIMIT_FIELDS if key in params}
            if not values or set(params) - (_LIMIT_FIELDS | {"expected_revision"}):
                raise MethodError("bad_request", "Provide MCP publication limits")
            try:
                desired.mcp = MCPConfig.model_validate(desired.mcp.model_dump() | values)
            except ValidationError:
                raise MethodError(
                    "bad_request", "MCP publication limits are outside retained bounds",
                ) from None
        else:
            name = self._name(params)
            existing = name in desired.mcp.servers
            if method in {"mcp.delete", "mcp.set_enabled"} and not existing:
                raise MethodError("not_found", "MCP server not found")
            if method == "mcp.delete":
                if set(params) - {"name", "expected_revision"}:
                    raise MethodError("bad_request", "Unexpected MCP deletion field")
                del desired.mcp.servers[name]
                runtime.pop(name, None)
                unavailable.pop(name, None)
                for field in ("headers", "env", "url"):
                    vault[_secret_path(name, field)] = None
                marker_name, marker_fields = name, set()
            else:
                if existing and name not in runtime:
                    if method == "mcp.set_enabled":
                        value = desired.mcp.servers[name].model_dump()
                    else:
                        try:
                            value = await secret_call(
                                self._hydrate_server, name, desired.mcp.servers[name],
                            )
                        except SecretStoreError:
                            raise MethodError("capability_unavailable", unavailable[name]) from None
                        except Exception:
                            raise MethodError(
                                "capability_unavailable",
                                "MCP configuration or credential marker is unavailable",
                            ) from None
                        unavailable.pop(name, None)
                else:
                    value = (copy.deepcopy(runtime[name]) if existing
                             else MCPServerConfig().model_dump())
                unmarked = existing and self._credential_fields(name) is None
                if unmarked and method == "mcp.save" and (
                    any(field + suffix in params for field in ("headers", "env")
                        for suffix in ("_set", "_remove"))
                    or "url" in params
                ):
                    raise MethodError(
                        "capability_unavailable",
                        "Reconnect with mcp.reconnect and an unlocked profile keyring "
                        "before credential edits",
                    )
                if method == "mcp.save":
                    # ``${VAR}`` in a public field takes effect at once and stays as typed
                    # (Odin 4.37.0). Headers and variables for the server are never expanded.
                    typed = {field: params[field] for field in _PUBLIC_FIELDS if field in params}
                    try:
                        params = {**params, **resolve_submitted(typed)}
                    except ValueError:
                        raise MethodError(
                            "bad_request",
                            "The MCP server names an environment variable that is not set",
                        ) from None
                self._patch_server(method, params, value)
                try:
                    row = MCPServerConfig.model_validate(value)
                    validate_server_config(name, row.model_dump())
                except (ValidationError, MCPConfigError, ValueError):
                    raise MethodError("bad_request", "Invalid MCP server configuration") from None
                if name not in unavailable:
                    runtime[name] = row.model_dump()
                public = row.model_dump()
                for field in ("headers", "env"):
                    if method != "mcp.set_enabled":
                        vault[_secret_path(name, field)] = (
                            json.dumps(public[field]) if public[field] else None
                        )
                    public[field] = {}
                raw_url = public["url"]
                try:
                    public["url"] = _public_url(raw_url) if raw_url else ""
                except ValueError:
                    raise MethodError("bad_request", "Invalid MCP endpoint") from None
                if len(raw_url.encode()) > 65536:
                    raise MethodError("bad_request", "MCP endpoint exceeds keyring bounds")
                if method != "mcp.set_enabled":
                    private = raw_url != public["url"]
                    if private and "url" in typed:
                        # The file and the keyring each get their part of it as typed.
                        raw_url, now = typed["url"], self._in_file().get(name, {})
                        try:
                            typed["url"] = address_in_file(raw_url, _public_url)
                        except ValueError:
                            raise MethodError(
                                "bad_request",
                                "This address uses a variable that also holds its sign-in or "
                                "query. Enter the address itself; that part goes to the keyring",
                            ) from None
                        if as_saved(now.get("url"), typed["url"]) != typed["url"]:
                            spelled_out = now
                    vault[_secret_path(name, "url")] = raw_url if private else None
                    marker_name = name
                    marker_fields = {
                        field for field in _CREDENTIAL_FIELDS
                        if vault[_secret_path(name, field)] is not None
                    }
                    if unmarked:
                        # A public edit must not erase unimported legacy secrets
                        # or assert that their absence has been proven.
                        vault = {}
                        marker_name = marker_fields = None
                desired.mcp.servers[name] = MCPServerConfig.model_validate(public)
            path = ("mcp", "servers", name)

        # Secret containers are persisted empty by their owning section. The
        # generic settings helper correctly rejects this route's secret leaves,
        # so use its same lock/writer/publish primitives, never a second YAML writer.
        value = desired.mcp.model_dump() if path == ("mcp",) else (
            desired.mcp.enabled if path == ("mcp", "enabled") else
            desired.mcp.servers[path[-1]].model_dump()
            if path[-1] in desired.mcp.servers else DELETE_CONFIG_PATH
        )
        changes = [(path, value)]
        if len(path) == 3 and value is not DELETE_CONFIG_PATH:
            # Only the fields this edit changes, so one it leaves alone keeps its ``${VAR}``
            # (Odin 4.37.0). The credential fields always go in empty.
            live = self.settings.config.mcp.servers.get(path[-1])
            before = {} if live is None else live.model_dump()
            saved = self._in_file().get(name, {}) if live is not None else {}
            # The writer matches args against their original flags and YAML
            # styles. Greedy value matching here can attach the wrong variable
            # before the writer even sees the edit.
            changes = [((*path, key), as_saved(saved.get(key), item)
                        if isinstance(item, list) and key != "args" else item)
                       for key, item in keep_placeholders(typed, value).items()
                       if key in _CREDENTIAL_FIELDS or key not in before or before[key] != item]
            if spelled_out is not None:
                # Alone, the writer would keep a ``${VAR}`` that the keyring cannot follow.
                changes = [(path, as_saved(spelled_out, keep_placeholders(typed, value))
                            | {"url": typed["url"]})]
        if method == "mcp.set_limits":
            changes = [(("mcp", key), getattr(desired.mcp, key)) for key in values]
        previous = {}
        touched = []
        marker_before = None
        marker_touched = False
        with self.settings._lock, _config_file_lock(self.settings.paths.config_file):
            self._check_revision(params)
            snapshot = self.settings._snapshot()
            write_started = False
            try:
                if marker_name is not None:
                    marker_path = self._marker_path(marker_name)
                    try:
                        marker_before = marker_path.read_text()
                    except FileNotFoundError:
                        pass
                    old_fields = self._credential_fields(marker_name)
                    if old_fields is None and not existing:
                        old_fields = set()
                    # Known-empty fields never require a keyring read/write.
                    vault = {key: item for key, item in vault.items()
                             if item is not None or old_fields is None
                             or key.rsplit(".", 1)[-1] in old_fields}
                    # Presence before secret writes fails closed after interruption.
                    marker_touched = True
                    self._write_marker(marker_name, (
                        set(_CREDENTIAL_FIELDS) if old_fields is None else old_fields
                    ) | marker_fields)
                for key, item in vault.items():
                    previous[key] = await secret_call(self.settings.secrets.get, key)
                    if previous[key] == item or (
                        "url" not in typed and key == _secret_path(marker_name, "url")
                        and _placeholder_still_accurate(previous[key], item)
                    ):
                        continue  # an address this edit does not type stays as it is stored
                    touched.append(key)  # failed-after-effect is also rolled back
                    result = (await secret_call(self.settings.secrets.set, key, item)
                              if item is not None
                              else await secret_call(self.settings.secrets.clear, key))
                    if result is False:
                        raise RuntimeError("keyring rejected write")
                if self._closed:
                    raise MethodError("capability_unavailable", "MCP service is closed")
                write_started = True
                _patch_config_paths(changes, path=self.settings.paths.config_file)
                if marker_name is not None:
                    self._write_marker(marker_name, marker_fields)
            except BaseException as exc:
                failed = False
                rollback_cancelled = False
                if write_started:
                    try:
                        self.settings._restore(snapshot)
                    except Exception:
                        failed = True
                for key in reversed(touched):
                    try:
                        def restore_secret():
                            result = (self.settings.secrets.set(key, previous[key])
                                      if previous[key] is not None
                                      else self.settings.secrets.clear(key))
                            if result is False:
                                raise RuntimeError("rollback refused")

                        await secret_call(restore_secret)
                    except asyncio.CancelledError:
                        # The worker has settled successfully. A repeated
                        # cancellation must not skip later secrets or markers.
                        rollback_cancelled = True
                    except Exception:
                        failed = True
                if marker_touched:
                    try:
                        if failed:
                            # Never restore a credential-free marker over an
                            # uncertain keyring rollback. Keep presence fenced.
                            self._write_marker(marker_name, set(_CREDENTIAL_FIELDS))
                        elif marker_before is None:
                            self._marker_path(marker_name).unlink(missing_ok=True)
                        elif not write_private_atomic(
                            self._marker_path(marker_name), marker_before,
                        ):
                            self.settings.secrets.durability_degraded = True
                            failed = True
                    except Exception:
                        failed = True
                if failed:
                    raise MethodError(
                        "internal_error", "MCP settings rollback is unproven", "outcome_unknown",
                    ) from None
                if isinstance(exc, asyncio.CancelledError) or rollback_cancelled:
                    raise asyncio.CancelledError
                if isinstance(exc, MethodError):
                    raise
                raise MethodError("internal_error", "MCP settings were not saved") from None
            self.settings._publish(desired, changes, True)
            self._unavailable = unavailable
            self._effective_limits = desired.mcp.model_copy(deep=True)
            # Durable desired state and synchronous unpublication are committed
            # without an await. Reachability is not a save precondition.
            transition = self.manager.stage_desired_state(
                enabled=desired.mcp.enabled, servers=runtime,
            )
        await self._finish(transition)
        if not self._started and not revoke_unstarted:
            await self.manager.start(wait_for_first_attempt=False)
            self._started = True
            self._startup_error = ""
        return {"saved": True, **self._status()}

    @staticmethod
    def _patch_server(method, params, value):
        if method == "mcp.set_enabled":
            if (set(params) - {"name", "enabled", "expected_revision"}
                    or type(params.get("enabled")) is not bool):
                raise MethodError("bad_request", "enabled must be a boolean")
            value["enabled"] = params["enabled"]
            return
        allowed = _PUBLIC_FIELDS | {
            "name", "expected_revision", "headers_set", "headers_remove", "env_set", "env_remove",
        }
        if set(params) - allowed:
            raise MethodError(
                "bad_request", "Unexpected MCP field; use credential patch operations",
            )
        for field in _PUBLIC_FIELDS:
            if field in params:
                item = params[field]
                if field == "enabled" and type(item) is not bool:
                    raise MethodError("bad_request", "enabled must be a boolean")
                if field == "timeout_seconds" and type(item) is not int:
                    raise MethodError("bad_request", "timeout_seconds must be an integer")
                value[field] = item
        for field in ("headers", "env"):
            if field + "_set" in params:
                value[field].update(_mapping(params[field + "_set"]))
            if field + "_remove" in params:
                remove = params[field + "_remove"]
                if (not isinstance(remove, list)
                        or any(not isinstance(key, str) for key in remove)):
                    raise MethodError(
                        "bad_request", "MCP credential removals must be key arrays",
                    )
                for key in remove:
                    value[field].pop(key, None)
            value[field] = _mapping(value[field])

    def prepare_settings(self, desired, changes):
        """Atomic composite-reload seam. Caller owns serialization and finish.

        apply() stages without I/O. Invoke finish() inside the composite apply
        before publishing the shared config. Admission limits follow this token,
        not the still-old settings root. Before apply, rollback is inert; after apply it stages
        the previous snapshot and drains retirement. Never automatically replay
        a tools/call during reload, reconnect, or rollback.
        """
        if self._closed:
            raise MethodError("capability_unavailable", "MCP service is closed")
        if any(
            path and path[0] == "mcp" and len(path) >= 4
            and path[3] in {"headers", "env"}
            for path, _ in changes
        ):
            raise MethodError(
                "bad_request", "MCP credential containers use mcp.save patch operations",
            )
        servers, unavailable = self._hydrate(desired)
        before_enabled = self.manager.global_enabled
        before_servers = self.manager.desired_servers()
        before_limits = self._effective_limits
        before_unavailable = self._unavailable.copy()
        service = self

        class PreparedMCP:
            transition = None
            applied = False

            def apply(self):
                if self.applied:
                    raise RuntimeError("MCP prepared change already applied")
                service._effective_limits = desired.mcp.model_copy(deep=True)
                service._unavailable = unavailable
                self.transition = service.manager.stage_desired_state(
                    enabled=desired.mcp.enabled, servers=servers,
                )
                self.applied = True
                return True

            async def finish(self):
                if self.transition is not None:
                    await service._finish(self.transition)
                    self.transition = None

            async def rollback(self):
                if self.applied:
                    service._effective_limits = before_limits
                    service._unavailable = before_unavailable
                    pending, self.transition = self.transition, None
                    previous = service.manager.stage_desired_state(
                        enabled=before_enabled, servers=before_servers,
                    )
                    if pending is not None:
                        await service._finish(pending)
                    await service._finish(previous)
                    self.applied = False

        return PreparedMCP()

    def reject_generic_credentials(self, desired, previous, changes):
        """Optional settings-owner hook: containers have a dedicated patch API."""
        raise MethodError(
            "bad_request", "MCP credential containers use mcp.save patch operations",
        )
