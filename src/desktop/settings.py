"""Profile settings transactions with real, injectable runtime owners."""

from __future__ import annotations

import asyncio
import copy
import inspect
import os
import re
import threading
from urllib.parse import urlsplit

from pydantic import TypeAdapter, ValidationError

from ..config.apply_registry import (
    REDACTED,
    build_meta_payload,
    config_revision,
    flatten,
    is_secret,
    schema_facts,
    spec_for,
)
from ..config.image_defaults import (
    IMAGE_MODEL_DEFAULTS,
    IMAGE_MODEL_PREFIX,
    read_image_model_metadata,
)
from ..config.persistence import (
    DELETE_CONFIG_PATH,
    _config_file_lock,
    _dump_atomic,
    _field_lookup,
    _load_document,
    _lookup,
    _patch_config_paths,
    _placeholder_still_accurate,
    _startup_view,
    preserve_submitted,
    resolve_submitted,
)
from ..config.schema import (
    _ENV_PLACEHOLDER,
    Config,
    SearchConfig,
    _ignore_unknown_config_keys,
    _known_config_data,
)
from ..dns import run_dns
from ..web.api.llm_admin import _validate_ollama_url
from .management import MethodError
from .provisioning import fresh_config
from .secrets import SecretStoreError, secret_call

_MISSING = object()
_LAX_INTEGER = TypeAdapter(int)
_SEARCH_FOLDER = ("search", "search_db_path")
_SEARCH_ALIASES = _field_lookup(SearchConfig)["search_db_path"][2]
# Everything else under ``computer`` is derived from the app's own session.
COMPUTER_SETTINGS = frozenset({"computer.enabled", "computer.open_app_allowlist"})
_PROVIDERS = frozenset(
    {
        "providers.codex.set",
        "providers.auxiliary.set",
        "providers.ollama.set",
        "providers.compat.set",
    }
)
METHODS = (
    frozenset(
        {"settings.schema", "settings.set", "secrets.set", "secrets.clear", "secrets.unlock",
         "models.image.intent"}
    )
    | _PROVIDERS
)
READ_METHODS = frozenset({"settings.schema"})


def _get(node, path, default=_MISSING):
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return default
        node = node[key]
    return node


def _put(node, path, value):
    for key in path[:-1]:
        if isinstance(node, list):
            node = node[int(key)]
        else:
            if not isinstance(node.get(key), (dict, list)):
                node[key] = {}
            node = node[key]
    if value is DELETE_CONFIG_PATH:
        if isinstance(node, list):
            node.pop(int(path[-1]))
        else:
            node.pop(path[-1], None)
    else:
        node[int(path[-1]) if isinstance(node, list) else path[-1]] = copy.deepcopy(value)


def _values(config):
    """The config as JSON values for revalidation.

    A compatible-provider effort nobody set stays unset (Odin 4.37.0): dumping its
    default would let an unrelated save change what direct requests send.
    """
    values = config.model_dump(mode="json")
    if "reasoning_effort" not in config.openai_compatible.model_fields_set:
        values["openai_compatible"].pop("reasoning_effort", None)
    return values


def saved_settings(paths, *, warn=True):
    """The saved settings as the next start reads them, ``${VAR}`` references filled in."""
    data = dict(_startup_view(paths.config_file.read_text()))
    return _ignore_unknown_config_keys(data) if warn else _known_config_data(data)


def _expanded(value, current):
    """Newly submitted text with its ``${VAR}`` references read, as at the next start.

    What the config already holds was read once and is left alone.
    """
    if value == current:
        return value
    if isinstance(value, dict):
        known = current if isinstance(current, dict) else {}
        resolve_submitted(dict.fromkeys(value))  # a reference cannot name a key
        return {key: _expanded(item, known.get(key)) for key, item in value.items()}
    if isinstance(value, list):
        return [item if isinstance(current, list) and item in current else resolve_submitted(item)
                for item in value]
    return resolve_submitted(value)


def _still_reads(saved, value):
    """Whether what the file has, its ``${VAR}`` references read, is *value*."""
    if isinstance(saved, dict) and isinstance(value, dict):
        return all(_still_reads(item, value.get(key, _MISSING)) for key, item in saved.items())
    if isinstance(saved, list) and isinstance(value, list):
        return len(saved) == len(value) and all(map(_still_reads, saved, value))
    return saved == value or _placeholder_still_accurate(saved, value)


def as_saved(saved, value, *, text_only=False):
    """*value*, with the ``${VAR}`` references *saved* has wherever it changes nothing.

    A list or map comes back whole from its page, references read. Written like that, saving
    one entry would replace the others' references in the file. An answer takes back text
    only: a number or a switch must stay one for the page.
    """
    if isinstance(saved, dict) and isinstance(value, dict):
        return {key: as_saved(saved.get(key), item, text_only=text_only)
                for key, item in value.items()}
    if isinstance(saved, list) and isinstance(value, list):
        rows, kept = list(saved), []
        for item in value:
            row = next((row for row in rows if _still_reads(row, item)), None)
            if row is not None:
                rows.remove(row)
            kept.append(as_saved(row, item, text_only=text_only))
        return kept
    respell = _placeholder_still_accurate(saved, value) and (
        isinstance(value, str) or not text_only)
    return str(saved) if respell else value


def _in_file(node, path):
    """What the file has at a record's dotted path. A map's key may have dots itself."""
    if not path:
        return node
    if path == ".".join(_SEARCH_FOLDER):
        # SearchConfig reads the legacy spelling first. Keep its variable in save receipts.
        for alias in _SEARCH_ALIASES:
            saved = _get(node, ("search", alias))
            if saved is not _MISSING:
                return saved
    entries = (enumerate(node) if isinstance(node, list)
               else node.items() if isinstance(node, dict) else ())
    return next((_in_file(item, path[len(str(key)) + 1:]) for key, item in entries
                 if f"{path}.".startswith(f"{key}.")), None)


def address_in_file(typed, public_url):
    """What the file gets of an address typed with a private part: *public_url* of it.

    The keyring gets the whole address, as typed too, so that both have the same ``${VAR}``
    references or none. ValueError when one variable holds both parts, so that the file could
    only get its value.
    """
    shown = public_url(typed)
    if resolve_submitted(shown) != public_url(resolve_submitted(typed)):
        raise ValueError("the variable holds a private part of the address")
    return shown


def _shows_a_variable(message, text):
    """Whether *message* has the value of a ``${VAR}`` in *text*, or a word of it."""
    for name, default in _ENV_PLACEHOLDER.findall(text):
        value = os.environ.get(name, default)
        words = [word for word in re.split(r"[\s:/]+", value) if len(word) > 3]
        if any(word in message for word in (*words, value) if word):
            return True
    return False


def _align_compatible_endpoint(candidate, before, submitted):
    """What a new endpoint brings with it (Odin 4.37.0): an exact catalogue address its
    preset, and another preset its own reasoning protocol, never the previous one's."""
    from ..llm.compatible_presets import HOSTED_PROVIDER_PRESETS

    section = candidate["openai_compatible"]
    url = section.get("base_url")
    if ("openai_compatible.preset" not in submitted and isinstance(url, str)
            and url.rstrip("/") != before["base_url"]):
        for name, preset in HOSTED_PROVIDER_PRESETS.items():
            if preset["base_url"] == url.rstrip("/"):
                section["preset"] = name
                break
    if (section.get("preset") != before["preset"]
            and "openai_compatible.reasoning_dialect" not in submitted):
        section["reasoning_dialect"] = None


def _handler(path):
    if path.startswith("openai_codex.auxiliary.") or path == "openai_codex.auxiliary":
        return "providers.auxiliary.set"
    for prefix, method in (
        ("openai_codex.", "providers.codex.set"),
        ("ollama.", "providers.ollama.set"),
        ("openai_compatible.", "providers.compat.set"),
        ("llm_provider.", "models.main.set"),
    ):
        if path.startswith(prefix):
            return method
    if path in {
        "agents.model",
        "agents.auto_model_allowlist",
        "agents.thinking_mode",
        "agents.model_selection_hints",
    } or path.startswith(("agents.auto_model_allowlist.", "agents.model_selection_hints.")):
        # A candidate with its own effort or thinking mode, and one model's description, are
        # leaves inside these two settings and change with them.
        return "models.agents.set"
    if path == "tools.disabled_tools":
        return "tools.set_enabled"
    if path in {"tools.command_timeout_seconds", "tools.tool_timeouts"} or path.startswith(
        "tools.tool_timeouts."
    ):
        return "tools.timeouts.set"
    if path in {"tools.default_host", "tools.allow_host_tofu", "tools.hosts"} or path.startswith(
        "tools.hosts."
    ):
        return "hosts.settings"
    if path == "computer.enabled":
        return "computer.activation.set"
    if path.startswith("mcp."):
        if path in {"mcp.max_published_tools_per_server", "mcp.max_published_tools_global"}:
            return "mcp.set_limits"
        return "mcp.set_global_enabled" if path == "mcp.enabled" else "mcp.save"
    if path.startswith("outbound_webhooks."):
        return "webhooks.outbound.save"
    return "settings.set"


def _error(message, code="bad_request", disposition="rejected"):
    return MethodError(code, message, disposition=disposition)


def _submits_ollama_url(method, changes):
    return method == "providers.ollama.set" and any(
        (path == ("ollama", "base_url") and value is not DELETE_CONFIG_PATH)
        or (path == ("ollama",) and isinstance(value, dict) and "base_url" in value)
        for path, value in changes
    )


def _ollama_url_error():
    return _error("ollama.base_url: must point to a local/private endpoint")


class SettingsService:
    METHODS = METHODS
    READ_METHODS = READ_METHODS

    def __init__(self, paths, secrets, *, config=None, owners=None):
        self.paths, self.secrets = paths, secrets
        self.owners = dict(owners or {})
        self._lock = threading.RLock()
        self._async_lock = asyncio.Lock()
        if config is None:
            values = _values(fresh_config(paths))
            self._merge(values, saved_settings(paths))
            config = Config.model_validate(values, context={"startup": True})
        from .ssh_sockets import normalize_config_sockets

        self.config = normalize_config_sockets(
            config if isinstance(config, Config) else Config.model_validate(config), paths
        )
        self._boot = self.config.model_dump(mode="json")
        self._applied = {}
        self._generation = 0
        self._keyring_checked = False
        self._keyring_error = None
        self._transaction_active = False
        self.ingress = None
        self._change_subscribers = set()

    def subscribe_changes(self, callback):
        self._change_subscribers.add(callback)
        return lambda: self._change_subscribers.discard(callback)

    def _notify_changes(self):
        for callback in tuple(self._change_subscribers):
            try:
                callback()
            except Exception:
                # An invalidation subscriber cannot undo adopted settings.
                pass

    @staticmethod
    def _merge(base, updates, prefix=""):
        """Lay the saved file over the defaults. As at a start, a map it has (model profiles,
        hosts) is all there is of it: no default entry is added."""
        for key, value in updates.items():
            path = f"{prefix}{key}"
            if (isinstance(value, dict) and isinstance(base.get(key), dict)
                    and schema_facts().get(path, {}).get("type") != "object"):
                SettingsService._merge(base[key], value, f"{path}.")
            else:
                base[key] = value

    def hydrate_secrets(self):
        with self._lock:
            values = self.config.model_dump(mode="json")
            try:
                for path, value in flatten(values):
                    if is_secret(path) and isinstance(value, str):
                        stored = self.secrets.get(path)
                        if stored is not None:
                            _put(values, tuple(path.split(".")), stored)
                        elif path.startswith("webhook.triggers.") and path.endswith(".secret"):
                            # Imported plaintext is never an ingress credential.
                            _put(values, tuple(path.split(".")), "")
            except SecretStoreError:
                self._keyring_error = "Profile keyring is unavailable or locked"
                self._keyring_checked = True
                self._notify_changes()
                return False
            hydrated = Config.model_validate(values, context={"startup": True})
            # Preserve composed config/email/tool references. Publish only
            # validated credential leaves after every keyring read succeeds.
            def publish(node, validated, prefix=""):
                if hasattr(type(validated), "model_fields"):
                    children = [
                        (key, getattr(validated, key)) for key in type(validated).model_fields
                    ]
                elif isinstance(validated, dict):
                    children = validated.items()
                elif isinstance(validated, list):
                    children = enumerate(validated)
                else:
                    return
                for key, value in children:
                    path = f"{prefix}.{key}" if prefix else str(key)
                    current = (node[key] if isinstance(node, (dict, list)) else getattr(node, key))
                    if isinstance(value, str) and is_secret(path):
                        if isinstance(node, (dict, list)):
                            node[key] = value
                        else:
                            setattr(node, key, value)
                    else:
                        publish(current, value, path)

            publish(self.config, hydrated)
            self._keyring_checked, self._keyring_error = True, None
            self._notify_changes()
            return True

    def audit_signing_key(self):
        """Resolve one profile audit authority without a settings read side effect.

        Readers and writers must consult the same keyring binding after restart.
        A locked keyring raises rather than silently interpreting signed history
        as unsigned. Hydrating an unrelated settings schema is never required.
        """
        stored = self.secrets.get("audit.hmac_key")
        return self.config.audit.hmac_key if stored is None else stored

    def _image_metadata(self):
        return read_image_model_metadata(self.paths.config_file, self.config)

    @property
    def revision(self):
        document, _ = _load_document(self.paths.config_file)
        return config_revision(
            {
                "config": self.config.model_dump(mode="json"),
                "saved": document,
                # Quoting a bare flow splice changes its meaning even though
                # both templates have the same parsed string representation.
                "source": self.paths.config_file.read_text(),
                "image_models": self._image_metadata(),
                "generation": self._generation,
            }
        )

    def _image_revision(self, metadata=None):
        return config_revision(metadata if metadata is not None else self._image_metadata())

    def schema(self):
        with self._lock:
            if not self._keyring_checked or self._keyring_error:
                try:
                    asyncio.get_running_loop()
                except RuntimeError:
                    self.hydrate_secrets()
                # Async owners preflight off-loop. A synchronous projection on
                # the loop must never implicitly enter credential I/O.
            metadata = self._image_metadata()
            payload = build_meta_payload(
                self.config.model_dump(mode="json"),
                boot_dump=self._boot,
                image_model_defaults=metadata,
            )
            payload["revision"] = self.revision
            payload["status"]["desired_revision"] = payload["revision"]
            counts = dict.fromkeys(payload["status"]["counts"], 0)
            # Native attachment is derived from the app's session, never
            # user-supplied platform paths. Turning computer use on and which
            # apps Odin may open are the owner's choices.
            payload["fields"] = [field for field in payload["fields"]
                if not field["path"].startswith("computer.")
                or field["path"] in COMPUTER_SETTINGS]
            for field in payload["fields"]:
                field["apply_handler"] = _handler(field["path"])
                if field["apply_mode"] == "live_apply":
                    field["save_effect"] = (
                        "Saving updates the profile through its runtime owner's transaction."
                    )
                    field["runtime_effect"] = (
                        f"Applied through {field['apply_handler']} when its owner succeeds."
                    )
                if field["sensitivity"] != "public":
                    field["secret_route"], field["default"] = "secrets.set", None
                    if self._keyring_error:
                        field.update(effective=None, configured=None, apply_state="unknown")
                if (
                    field["apply_mode"] == "live_apply"
                    and field["path"] in self._applied
                    and not (self._keyring_error and is_secret(field["path"]))
                ):
                    field["effective"] = self._applied[field["path"]]
                    field["apply_state"] = "applied"
                counts[field["apply_state"]] += 1
            payload["status"]["counts"] = counts
            payload["status"]["keyring_error"] = self._keyring_error
            payload["image_models"] = metadata
            payload["image_models_revision"] = self._image_revision(metadata)
            return payload

    def get_fields(self, paths=None):
        fields = self.schema()["fields"]
        if paths is None:
            return fields
        wanted = {".".join(path) if not isinstance(path, str) else path for path in paths}
        return [record for record in fields if record["path"] in wanted]

    def _check_revision(self, expected):
        if expected is not None and expected != self.revision:
            raise _error(
                "Settings changed; refresh before retrying", "stale_binding", "stale_binding"
            )

    def _normalize_changes(self, changes):
        if not isinstance(changes, list):
            raise _error("changes must be an array")
        out, seen = [], set()
        for change in changes:
            if not isinstance(change, dict) or not isinstance(change.get("path"), str):
                raise _error("Every change must name a setting path")
            if set(change) == {"path", "delete"} and change["delete"] is True:
                value = DELETE_CONFIG_PATH
            elif set(change) == {"path", "value"}:
                value = change["value"]
            else:
                raise _error(f"{change['path']}: specify value or delete: true")
            path = tuple(change["path"].split("."))
            if any(not segment for segment in path) or path in seen:
                raise _error(f"{change['path']}: invalid or duplicate setting path")
            seen.add(path)
            out.append((path, value))
        return out

    def _prepare(self, changes, method, *, secret=False):
        current = self.config.model_dump(mode="json")
        candidate = _values(self.config)
        source, referenced = {}, False
        if not secret:  # a credential goes to the keyring as typed
            changes, submitted_changes = [], changes
            for path, value in submitted_changes:
                if value is not DELETE_CONFIG_PATH and isinstance(path, tuple) and path:
                    _put(source, path, value)
                    try:
                        typed, value = value, _expanded(value, _get(current, path, None))
                        referenced = referenced or typed != value
                    except ValueError:
                        raise _error(f"{'.'.join(map(str, path))}: names an environment variable "
                                     "that is not set") from None
                changes.append((path, value))
        defaults = fresh_config(self.paths).model_dump(mode="json")
        facts = schema_facts()
        for path, value in changes:
            if (
                not isinstance(path, tuple)
                or not path
                or any(not isinstance(p, str) or not p for p in path)
            ):
                raise _error("Invalid setting path")
            dotted = ".".join(path)
            if path[0] == "computer" and dotted not in COMPUTER_SETTINGS:
                raise _error("Computer native configuration is derived from the session")
            present = _get(current, path)
            in_map = any(facts.get(".".join(path[:i]), {}).get("type") == "object"
                         for i in range(1, len(path)))
            if present is _MISSING and dotted not in facts and not in_map:
                raise _error(f"{dotted}: no such setting")
            leaves = flatten(present if value is DELETE_CONFIG_PATH else value, dotted) or [
                (dotted, value)
            ]
            if (
                method == "providers.codex.set"
                and len(path) >= 2
                and path[1] in {"retry", "connection_pool", "context_compression"}
            ):
                for leaf, _ in leaves:
                    if _get(current, tuple(leaf.split("."))) is _MISSING:
                        raise _error(f"{leaf}: unknown provider setting")
            if dotted.startswith("outbound_webhooks.targets") and value is not DELETE_CONFIG_PATH:
                for leaf, leaf_value in leaves:
                    if (
                        leaf.endswith(".url")
                        and isinstance(leaf_value, str)
                        and urlsplit(leaf_value).username is not None
                    ):
                        raise _error(f"{leaf}: credential-bearing URLs belong in the keyring")
            for leaf, leaf_value in leaves:
                if is_secret(leaf) and not secret:
                    if not (
                        method.startswith("webhooks.outbound.")
                        and ((leaf.endswith(".secret") and leaf_value == "")
                             or (leaf == "outbound_webhooks.targets" and leaf_value == []))
                    ):
                        raise _error(f"{leaf}: a secret; use secrets.set or secrets.clear")
                right = _handler(leaf)
                allowed = method == right
                if method == "models.main.set" and leaf in {
                    "openai_codex.reasoning_effort", "openai_compatible.reasoning_effort"
                }:
                    # Dependent model/effort pairs share the main switch transaction.
                    allowed = True
                if right == "hosts.settings" and method.startswith("hosts."):
                    allowed = True
                if right.startswith("webhooks.outbound.") and method.startswith(
                    "webhooks.outbound."
                ):
                    allowed = True
                if not allowed:
                    raise _error(f"{leaf}: changed through {right}")
            if value is DELETE_CONFIG_PATH:
                # An entry of a map, and an effort that then is unset again, are gone after
                # the next start too; any other setting goes back to its default.
                gone = in_map or dotted == "openai_compatible.reasoning_effort"
                default = DELETE_CONFIG_PATH if gone else _get(defaults, path)
                _put(candidate, path, DELETE_CONFIG_PATH if default is _MISSING else default)
            else:
                _put(candidate, path, value)
        submitted = {leaf for path, value in changes
                     for leaf, _ in flatten(value, ".".join(path))}
        endpoint = any(path.startswith("openai_compatible.") for path in submitted)
        if endpoint:
            _align_compatible_endpoint(candidate, current["openai_compatible"], submitted)
        self._validate_route_values(method, candidate, changes)
        try:
            from .ssh_sockets import normalize_config_sockets

            desired = normalize_config_sockets(Config.model_validate(candidate), self.paths)
        except ValidationError as exc:
            first = exc.errors(include_input=False, include_context=False)[0]
            path = ".".join(map(str, first["loc"])) or (
                ".".join(changes[0][0]) if changes else "config"
            )
            reason = first["msg"]
            if referenced or _shows_a_variable(reason, self.paths.config_file.read_text()):
                reason = "not valid with what a variable holds"
            raise _error(f"{path}: {reason}") from None
        result = desired.model_dump(mode="json")
        normalized = []
        for path, value in changes:
            resolved = _get(result, path)
            if resolved is _MISSING and value is not DELETE_CONFIG_PATH:
                raise _error(f"{'.'.join(path)}: no such setting")
            if (value is not DELETE_CONFIG_PATH and isinstance(resolved, dict)
                    and path in {("image",), ("image", "openai"), ("search",)}):
                # Forms submit defaults along with pins. Leaf persistence lets
                # the image writer retain absence for followed model defaults
                # and the search writer keep the folder key already in the file.
                normalized.extend((tuple(leaf.split(".")), item)
                                  for leaf, item in flatten(resolved, ".".join(path)))
            else:
                normalized.append(
                    (path, DELETE_CONFIG_PATH if value is DELETE_CONFIG_PATH else resolved)
                )
        for key in ("preset", "reasoning_dialect") if endpoint else ():
            path = ("openai_compatible", key)
            if ".".join(path) not in submitted and _get(result, path) != _get(current, path):
                normalized.append((path, _get(result, path)))
        document, _ = _load_document(self.paths.config_file)
        # Keep the writer's ordinary no-op path for current-only files, including
        # anchored sections. Only persistence needs aliases, never runtime owners.
        writes = []
        for path, value in normalized:
            if path == _SEARCH_FOLDER and any(
                _get(tree, ("search", alias)) is not _MISSING
                for tree in (document, source) for alias in _SEARCH_ALIASES
            ):
                writes.append((path, value, _SEARCH_ALIASES))
            else:
                writes.append((path, value))
        try:
            # Owners get the values that take effect; the file keeps ``${VAR}`` as typed.
            stored = preserve_submitted(writes, source)
        except ValueError:
            raise _error("A list with environment variables cannot be saved as written; "
                         "check its entries") from None
        # The writer itself keeps the reference of a single value that does not change.
        return desired, normalized, [
            (path, as_saved(_lookup(document, path), value)
             if isinstance(value, (dict, list)) else value, *aliases)
            for path, value, *aliases in stored
        ]

    def _validate_route_values(self, method, candidate, changes):
        paths = {".".join(path) for path, _ in changes}
        if method == "providers.ollama.set":
            if "ollama.timeout" in paths:
                try:
                    value = int(candidate["ollama"]["timeout"])
                    if not 10 <= value <= 3600:
                        raise ValueError
                except (ValueError, TypeError):
                    raise _error("ollama.timeout: must be between 10 and 3600") from None
                candidate["ollama"]["timeout"] = value
        if method == "providers.codex.set":
            if ("openai_codex.reasoning_effort" in paths
                    and candidate["openai_codex"]["reasoning_effort"] not in {
                        "none", "low", "medium", "high", "xhigh", "max",
                    }):
                raise _error("openai_codex.reasoning_effort: invalid reasoning effort")
            for name in ("request_timeout_seconds", "stream_stall_timeout_seconds"):
                if f"openai_codex.{name}" not in paths:
                    continue
                value = candidate["openai_codex"][name]
                if isinstance(value, bool):
                    raise _error(f"openai_codex.{name}: must be an integer")
                # Odin's API parses these two with pydantic's lax integer rule before its
                # strict save (Odin 4.14, #640): "600.0" or "90" saves as an integer.
                try:
                    candidate["openai_codex"][name] = _LAX_INTEGER.validate_python(value)
                except ValidationError:
                    raise _error(f"openai_codex.{name}: must be an integer") from None
            if (
                "openai_codex.agent_reasoning_effort" in paths
                and candidate["openai_codex"]["agent_reasoning_effort"] == ""
            ):
                candidate["openai_codex"]["agent_reasoning_effort"] = None

    def _owner(self, method, changes):
        hook = self.owners.get(method)
        needs_owner = any(
            spec_for(".".join(path)).apply_mode == "live_apply" for path, _ in changes
        )
        if needs_owner and method in _PROVIDERS | {"settings.set"} and hook is None:
            raise _error(f"{method}: runtime owner is unavailable", "capability_unavailable")
        return hook

    def _snapshot(self):
        document, mode = _load_document(self.paths.config_file)
        return copy.deepcopy(document), mode, self.paths.config_file.read_text()

    def _restore(self, snapshot):
        _dump_atomic(
            snapshot[0], self.paths.config_file.resolve(), snapshot[1], raw_text=snapshot[2])

    def _publish(self, desired, changes, applied):
        self.config = desired
        self._generation += 1
        if applied:
            values = dict(flatten(desired.model_dump(mode="json")))
            for path, _ in changes:
                dotted = ".".join(path)
                for leaf, value in values.items():
                    if (leaf == dotted or leaf.startswith(dotted + ".")) and spec_for(
                        leaf
                    ).apply_mode == "live_apply":
                        self._applied[leaf] = REDACTED if is_secret(leaf) and value else value
        self._notify_changes()

    def confirm_applied(self, changes):
        """A section owner calls this only after its actual adoption succeeds."""
        with self._lock:
            self._publish(self.config, changes, True)

    async def _prepare_owner(self, hook, desired, changes):
        prepare = (getattr(hook, "prepare_settings_async", None)
                   or getattr(hook, "prepare_settings", None))
        if prepare is not None:
            token = prepare(desired, changes)
            return await token if inspect.isawaitable(token) else token
        return None

    async def _apply_owner(self, hook, token, desired, changes):
        if token is not None:
            result = token.apply()
        elif hook is not None:
            result = hook(desired, self.config, changes)
        else:
            return
        if inspect.isawaitable(result):
            result = await result
        self._owner_result(result)

    async def _discard_owner(self, token):
        if token is not None:
            result = token.rollback()
            if inspect.isawaitable(result):
                await result

    @staticmethod
    def _owner_result(result):
        if result is False or (
            isinstance(result, dict)
            and (result.get("committed") is False or result.get("success") is False)
        ):
            raise RuntimeError("Runtime owner rejected the candidate")

    def _result(self, changes):
        wanted = [".".join(path) for path, _ in changes]
        records = [
            field
            for field in self.get_fields()
            if any(field["path"] == path or field["path"].startswith(path + ".") for path in wanted)
        ]
        # A save's answer is kept on disk: a ``${VAR}`` is in it, not what the variable holds.
        document = self.in_file()
        for field in records:
            saved = _in_file(document, field["path"])
            field.update({key: as_saved(saved, field[key], text_only=True)
                          for key in ("desired", "effective")})
        return {"revision": self.revision, "fields": records}

    def in_file(self, path=""):
        """What the settings file has at a dotted path, each ``${VAR}`` as it is spelled there."""
        document, _ = _load_document(self.paths.config_file)
        return _in_file(document, path)

    def save_changes(self, changes, *, method="settings.set", expected_revision=None, write=None):
        """Synchronous persistence helper; section caller owns runtime apply.

        *write* is the section's own writer for these changes, called with the file locked.
        """
        if self._transaction_active:
            raise _error(
                "Settings owner transaction is in progress", "stale_binding", "stale_binding"
            )
        with self._lock, _config_file_lock(self.paths.config_file):
            self._check_revision(expected_revision)
            changes = list(changes)
            desired, normalized, stored = self._prepare(changes, method)
            if _submits_ollama_url(method, changes):
                try:
                    _validate_ollama_url(desired.ollama.base_url)
                except ValueError:
                    raise _ollama_url_error() from None
            try:
                if write is None:
                    _patch_config_paths(stored, path=self.paths.config_file)
                else:
                    write()
            except Exception:
                raise _error("Configuration not saved", "internal_error") from None
            self._publish(desired, normalized, False)
            return self._result(normalized)

    def _rollback(self, snapshot, method):
        try:
            self._restore(snapshot)
        except Exception:
            raise _error(
                f"{method}: apply failed and saved settings could not be restored",
                "internal_error",
                "outcome_unknown",
            ) from None

    async def _save_async(self, changes, method, expected_revision):
        check_url = _submits_ollama_url(method, changes)
        if check_url:
            # Keep our place under _async_lock, but leave the file, readers and
            # provider free during DNS. Recheck the revision before committing.
            with self._lock, _config_file_lock(self.paths.config_file):
                self._check_revision(expected_revision)
                desired, normalized, stored = self._prepare(changes, method)
            try:
                await run_dns(_validate_ollama_url, desired.ollama.base_url)
            except ValueError:
                raise _ollama_url_error() from None
        with self._lock, _config_file_lock(self.paths.config_file):
            self._check_revision(expected_revision)
            if not check_url:
                desired, normalized, stored = self._prepare(changes, method)
            hook = self._owner(method, normalized)
            token = await self._prepare_owner(hook, desired, normalized)
            snapshot = self._snapshot()
            try:
                _patch_config_paths(stored, path=self.paths.config_file)
            except Exception:
                await self._discard_owner(token)
                raise _error("Configuration not saved", "internal_error") from None
            try:
                await self._apply_owner(hook, token, desired, normalized)
            except BaseException as exc:
                try:
                    await self._discard_owner(token)
                finally:
                    self._rollback(snapshot, method)
                if isinstance(exc, asyncio.CancelledError):
                    raise
                raise _error(
                    f"{method}: configuration not applied; saved settings restored",
                    "internal_error",
                ) from None
            self._publish(desired, normalized, hook is not None)
            return self._result(normalized)

    async def _secret(self, method, params):
        if set(params) != ({"path", "value"} if method == "secrets.set" else {"path"}):
            raise _error("Secret operation accepts only path and its write-only value")
        path = params.get("path")
        if not isinstance(path, str) or not path or not is_secret(path):
            raise _error("path must name a secret setting")
        segments = tuple(path.split("."))
        if (
            _get(self.config.model_dump(mode="json"), segments) is _MISSING
            and path not in schema_facts()
        ):
            raise _error(f"{path}: no such secret setting")
        value = params.get("value", "") if method == "secrets.set" else ""
        if method == "secrets.set" and (
            not isinstance(value, str)
            or not value
            or value == REDACTED
            or len(value.encode("utf-8")) > 65536
        ):
            raise _error(f"{path}: secret must be a nonempty bounded string, not a redaction mask")
        owner = _handler(path)
        with self._lock, _config_file_lock(self.paths.config_file):
            desired, _, _ = self._prepare([(segments, value)], owner, secret=True)
            hook = self._owner(owner, [(segments, value)])
            token = await self._prepare_owner(hook, desired, [(segments, value)])
            snapshot = self._snapshot()
            before = _MISSING
            try:
                before = await secret_call(self.secrets.get, path)
                if method == "secrets.set":
                    await secret_call(self.secrets.set, path, value)
                else:
                    await secret_call(self.secrets.delete, path)
                _patch_config_paths([(segments, DELETE_CONFIG_PATH)], path=self.paths.config_file)
                await self._apply_owner(hook, token, desired, [(segments, value)])
            except BaseException as exc:
                try:
                    await self._discard_owner(token)
                    if before is not _MISSING:
                        if before is None:
                            await secret_call(self.secrets.delete, path)
                        else:
                            await secret_call(self.secrets.set, path, before)
                    self._restore(snapshot)
                except Exception:
                    raise _error(
                        "Credential transaction failed and rollback is unproven",
                        "internal_error",
                        "outcome_unknown",
                    ) from None
                if isinstance(exc, asyncio.CancelledError):
                    raise
                if isinstance(exc, SecretStoreError):
                    self._keyring_checked = True
                    self._keyring_error = "Profile keyring is unavailable or locked"
                raise _error(
                    "Credential not applied; previous saved credential restored",
                    "keyring_unavailable"
                    if isinstance(exc, SecretStoreError)
                    else "internal_error",
                ) from None
            self._keyring_checked, self._keyring_error = True, None
            self._publish(desired, [(segments, value)], hook is not None)
            return {"set": method == "secrets.set"}

    def _image_intent(self, params):
        operations = params.get("operations")
        if (
            set(params) != {"expected_revision", "operations"}
            or not isinstance(operations, dict)
            or not operations
            or not set(operations).issubset(IMAGE_MODEL_DEFAULTS)
            or any(value not in ("follow", "pin") for value in operations.values())
        ):
            raise _error("operations must map image_model and/or outer_model to follow or pin")
        with self._lock, _config_file_lock(self.paths.config_file):
            metadata = self._image_metadata()
            if params["expected_revision"] != self._image_revision(metadata):
                raise _error(
                    "Image model intent changed; refresh before retrying",
                    "stale_binding",
                    "stale_binding",
                )
            changes = [
                (
                    IMAGE_MODEL_PREFIX + (leaf,),
                    metadata[leaf]["default" if op == "follow" else "effective"],
                )
                for leaf, op in operations.items()
            ]
            desired, normalized, stored = self._prepare(changes, "settings.set")
            try:
                _patch_config_paths(
                    stored, path=self.paths.config_file, image_model_intent=operations
                )
            except Exception:
                raise _error("Image model intent not saved", "internal_error") from None
            self._publish(desired, normalized, False)
            metadata = self._image_metadata()
            return {
                "image_models": metadata,
                "image_models_revision": self._image_revision(metadata),
                "revision": self.revision,
            }

    async def handle(self, method, params):
        # Activation is advertised by the computer owner, not twice by the
        # settings service. Its existing transaction format still owns writes.
        if method not in self.METHODS and method != "computer.activation.set":
            raise _error("Unknown settings method", "method_not_found")
        if not isinstance(params, dict):
            raise _error("params must be an object")
        if method == "secrets.unlock":
            await self.unlock_prompt(params)
            return await self.finish_unlock()
        async with self._async_lock:
            if method == "settings.schema":
                return await secret_call(self.schema)
            self._transaction_active = True
            try:
                if method in {"secrets.set", "secrets.clear"}:
                    result = await self._secret(method, params)
                elif method == "models.image.intent":
                    result = self._image_intent(params)
                else:
                    if set(params) != {"expected_revision", "changes"} or not isinstance(
                        params["expected_revision"], str
                    ):
                        raise _error("expected_revision and changes are required")
                    result = await self._save_async(
                        self._normalize_changes(params["changes"]), method,
                        params["expected_revision"]
                    )
            finally:
                self._transaction_active = False
                self._notify_changes()
            if self.ingress is not None:
                await self.ingress.sync()
            return result

    async def unlock_prompt(self, params):
        """No settings lock is held while an owner's native prompt is pending."""
        if params:
            raise _error("secrets.unlock accepts an empty object")
        try:
            await self.secrets.unlock()
        except TimeoutError:
            raise _error("Profile keyring unlock timed out", "keyring_unavailable",
                         "outcome_unknown") from None
        except SecretStoreError:
            raise _error(
                "Profile keyring is unavailable or locked", "keyring_unavailable",
            ) from None

    async def finish_unlock(self):
        async with self._async_lock:
            if not await secret_call(self.hydrate_secrets):
                raise _error("Profile keyring is unavailable or locked", "keyring_unavailable")
            return {"unlocked": True}

    async def reload(self):
        """Reload saved state only through an attached atomic composite owner.

        Independent sequential owner swaps cannot honestly roll back a partly
        adopted provider graph. Composition must supply the reload owner rather
        than treat replacing the desired Config object as successful reload.
        """
        async with self._async_lock:
            with self._lock, _config_file_lock(self.paths.config_file):
                try:
                    values = _values(fresh_config(self.paths))
                    self._merge(values, saved_settings(self.paths))
                    desired = Config.model_validate(values, context={"startup": True})
                    values = _values(desired)
                    for path, value in flatten(values):
                        if is_secret(path) and isinstance(value, str):
                            stored = await secret_call(self.secrets.get, path)
                            if stored is not None:
                                _put(values, tuple(path.split(".")), stored)
                            elif path.startswith("webhook.triggers.") and path.endswith(".secret"):
                                _put(values, tuple(path.split(".")), "")
                    from .ssh_sockets import normalize_config_sockets

                    # The saved values passed above with startup compatibility; adding the
                    # keyring's values must not refuse a legacy numeric value that loads.
                    desired = normalize_config_sockets(
                        Config.model_validate(values, context={"startup": True}), self.paths
                    )
                    values = desired.model_dump(mode="json")
                except Exception:
                    raise _error(
                        "Saved configuration or keyring could not be loaded",
                        "capability_unavailable",
                    ) from None
                old = dict(flatten(self.config.model_dump(mode="json")))
                changes = [
                    (tuple(path.split(".")), value)
                    for path, value in flatten(values)
                    if old.get(path, _MISSING) != value
                ]
                hook = self.owners.get("runtime.reload")
                if changes and hook is None:
                    raise _error(
                        "Atomic configuration reload owner is unavailable", "capability_unavailable"
                    )
                self._transaction_active = True
                token = None
                try:
                    token = await self._prepare_owner(hook, desired, changes)
                    await self._apply_owner(hook, token, desired, changes)
                except BaseException:
                    await self._discard_owner(token)
                    raise
                finally:
                    self._transaction_active = False
                    self._notify_changes()
                self._publish(desired, changes, hook is not None)
                self._transaction_active = False
                if self.ingress is not None:
                    await self.ingress.sync()
                return {"revision": self.revision, "fields": self.get_fields()}
