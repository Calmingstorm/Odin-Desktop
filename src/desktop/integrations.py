"""Desktop outbound integration management, without an HTTP or inbound server.

The retained dispatcher owns URL/event validation, delivery and statistics.
Only its desired targets are persisted here. Signing keys live exclusively in
the profile keyring; dispatcher adoption follows durable configuration writes.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from contextlib import nullcontext
from copy import deepcopy
from functools import partial
from typing import Any
from urllib.parse import urlparse

from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarstring import SingleQuotedScalarString

from ..config.persistence import (
    _config_file_lock,
    _dump_atomic,
    _flatten,
    _load_document,
    _yaml11_safe,
    keep_placeholders,
    resolve_submitted,
)
from ..config.schema import OutboundWebhookTarget
from ..config.webhook_text import WebhookTextPatch
from ..notifications.outbound_webhooks import OutboundWebhookDispatcher
from .errors import refusal_reason
from .management import MethodError
from .secrets import secret_call
from .settings import address_in_file, as_saved

METHODS = frozenset({
    "webhooks.outbound.list", "webhooks.outbound.save", "webhooks.outbound.delete",
    "webhooks.outbound.test", "integrations.email.get",
})
READ_METHODS = frozenset({"webhooks.outbound.list", "integrations.email.get"})
_FIELDS = ("name", "url", "secret", "events", "enabled", "scrub_secrets", "verify_ssl")
# Where ``${VAR}`` is read. A signing secret goes to the keyring as typed.
_REFERENCES = ("name", "url", "events")
# What a row says about the keyring.
_MARKERS = ("signing_key_stored", "private_url_stored")
_TARGET_PATH = ("outbound_webhooks", "targets")


def _runtime_id(row: Any, index: int) -> str:
    return row.id or uuid.uuid5(
        uuid.NAMESPACE_URL, f"outbound-webhook:{index}:{row.url}"
    ).hex[:12]


def _runtime_ids(rows: Any) -> list[str]:
    """Every row's ID: its own, or one made from its place and address. No two rows share one."""
    ids: list[str] = []
    for index, row in enumerate(rows):
        ident, seed = _runtime_id(row, index), f"outbound-webhook:{index}:{row.url}"
        while ident in ids or ident != row.id and any(ident == other.id for other in rows):
            seed += "+"
            ident = uuid.uuid5(uuid.NAMESPACE_URL, seed).hex[:12]
        ids.append(ident)
    return ids


def _secret_name(ident: str) -> str:
    # Configured IDs need not fit the vault's bounded identifier grammar.
    return "outbound_webhook_" + uuid.uuid5(uuid.NAMESPACE_URL, ident).hex


def _url_secret_name(ident: str) -> str:
    return "outbound_webhook_url_" + uuid.uuid5(uuid.NAMESPACE_URL, ident).hex


def _public_url(url: str) -> str:
    parsed = urlparse(url)
    return parsed._replace(netloc=parsed.netloc.rsplit("@", 1)[-1]).geturl()


def _name_for(url: str) -> str:
    """What a webhook without a name shows: its address, without the parts that can be secret."""
    return urlparse(_public_url(url))._replace(query="", fragment="").geturl()


class _RowText(WebhookTextPatch):
    """Odin's text editor, for two layouts more."""

    def _replace_value(self, key, value, replacement):
        """Also a list that starts in its key's own column, as every ordinary settings save
        writes one: the new list, on one line, cannot start there."""
        super()._replace_value(key, value, replacement)
        if value.start_mark.column == key.start_mark.column:
            self._splice(value.start_mark.index, value.start_mark.index, "  ")

    def _indented(self, value, indent):
        """Also a new row for a list indented by one space: less than the row has by itself."""
        lines = super()._indented(value, max(indent, 0))
        return lines if indent >= 0 else "".join(
            line[-indent:] for line in lines.splitlines(keepends=True))


def write_rows(path, edits, added=None, removed=None):
    """Change webhooks in the file by their place there, and nothing else. The caller has its lock.

    As in Odin the text itself is edited: the writer of the other settings would take along the
    comments after a list or a row it replaces. And YAML anchors are refused: through one, a
    change would reach another row. Odin's own patch_webhook_targets looks for a row by its ID,
    which a second row can have too.
    """
    path = path.resolve()  # a linked settings file stays a link
    document, mode = _load_document(path)
    with path.open(newline="") as stream:
        text = stream.read()
    source = _RowText(text)
    edits = {place: _yaml11_safe(edit) for place, edit in edits.items()}
    if document.get("outbound_webhooks") is None:
        document["outbound_webhooks"] = CommentedMap()
    if document["outbound_webhooks"].get("targets") is None:
        document["outbound_webhooks"]["targets"] = CommentedSeq()
    rows = document["outbound_webhooks"]["targets"]
    for place, edit in edits.items():
        for field, value in edit.items():
            if rows[place].fa.flow_style() and isinstance(value, str) and "${" in value:
                # In a row on one line the brace would start a map. Elsewhere no quotes: with
                # them, an apostrophe in a later value would stop the next start.
                edit[field] = SingleQuotedScalarString(value)
            rows[place][field] = edit[field]
        source.update(place, edit)
    written = {place - (removed is not None and place > removed): edit
               for place, edit in edits.items()}
    if removed is not None:
        del rows[removed]
        source.delete(removed)
    if added is not None:
        added = written[len(rows)] = _yaml11_safe(added)
        rows.append(CommentedMap(added))
        source.append(added)
    source.validate(document)
    _dump_atomic(
        document, path, mode, raw_text=source.text, offline=True,
        guard=(text, [_TARGET_PATH],
               [(((*_TARGET_PATH, *field),), value) for field, value in _flatten(written)]),
    )


class ProfileOutboundWebhookDispatcher(OutboundWebhookDispatcher):
    """Retained delivery with live profile targets and one shutdown owner.

    Construction is inert: no keyring read, transport, background task or ingress.
    Target qualification is atomic. Credentialed and legacy-unmarked rows are
    requalified so locking or unlocking the vault never requires a config edit.
    """

    def __init__(self, get_config, *, secrets=None):
        super().__init__()
        self._get_config = get_config
        self._secrets = secrets
        self._adopted_rows = None
        self._skipped_targets = []
        # Shared by qualification and management transactions, never acquired
        # on an async delivery path. Workers may not publish stale signing keys
        # across a concurrent save/rollback on this same retained owner.
        self._target_lock = threading.RLock()
        self._closed = False
        self._deliveries = set()

    def _sync(self):
        with self._target_lock:
            while True:
                config = self._sync_locked()
                if config is not None:
                    return config

    def _sync_locked(self):
        if self._closed:
            raise MethodError("unavailable", "outbound webhook owner is closed")
        config = deepcopy(self._get_config().outbound_webhooks)
        rows = [row.model_dump() for row in config.targets]
        if rows != self._adopted_rows or any(
            row.signing_key_stored is not False or row.private_url_stored is not False
            for row in config.targets
        ):
            candidate = OutboundWebhookDispatcher()
            skipped = []
            for ident, row in zip(_runtime_ids(config.targets), config.targets):
                if row.secret or urlparse(row.url).username is not None:
                    raise MethodError(
                        "unavailable", "outbound webhook secrets require keyring storage")
                secret = ""
                private_url = None
                try:
                    if self._secrets is None and (
                        row.signing_key_stored is not False or row.private_url_stored is not False
                    ):
                        raise ValueError("profile keyring is unavailable")
                    if row.signing_key_stored is not False:
                        secret = self._secrets.get(_secret_name(ident)) if self._secrets else None
                        if row.signing_key_stored and not secret:
                            raise ValueError("stored signing key is missing")
                    if row.private_url_stored is not False:
                        private_url = resolve_submitted(
                            self._secrets.get(_url_secret_name(ident)) if self._secrets else None)
                        if row.private_url_stored and not private_url:
                            raise ValueError("stored private URL is missing")
                        if private_url and (
                            private_url == row.url or _public_url(private_url) != row.url
                        ):
                            raise ValueError("stored private URL is missing or stale")
                    secret = secret or ""
                except Exception:
                    # Do not expose backend exception text or downgrade a signed
                    # or authenticated target to an unsigned/public delivery.
                    skipped.append({"id": ident, "name": row.name, "url": row.url,
                                    "reason": "outbound webhook keyring credentials "
                                              "are unavailable"})
                    continue
                try:
                    # Requalifying an unchanged row keeps the adopted target: a row
                    # without a stored created_at keeps its first one, as in Odin.
                    adopted = self._webhooks.get(ident)
                    target = candidate.register(**row.model_dump(exclude={
                        "id", "secret", "url", "signing_key_stored", "private_url_stored",
                        "created_at"}),
                        url=private_url or row.url, webhook_id=ident, secret=secret,
                        created_at=row.created_at or (adopted.created_at if adopted else ""))
                    target.name = row.name or _name_for(row.url)
                except ValueError:
                    continue
            # Config replacement/in-place edits can occur while the vault is
            # answering. Qualify a fresh snapshot instead of publishing old rows.
            if self._get_config().outbound_webhooks != config:
                return None
            if self._closed:
                raise MethodError("unavailable", "outbound webhook owner is closed")
            self._webhooks = {
                ident: self._webhooks[ident] if self._webhooks.get(ident) == target else target
                for ident, target in candidate._webhooks.items()
            }
            self._adopted_rows = deepcopy(rows)
            self._skipped_targets = skipped
        self._scrub = config.scrub_secrets
        self._rate_limit_seconds = max(0.0, config.rate_limit_seconds)
        return config

    def get_status(self):
        self._sync()
        status = super().get_status()
        if self._skipped_targets:
            status["skipped_webhooks"] = deepcopy(self._skipped_targets)
        return status

    async def dispatch(self, event_type, data, **kwargs):
        if self._closed:
            return []
        task = asyncio.current_task()
        self._deliveries.add(task)
        try:
            config = await secret_call(self._sync)
            if self._closed or not config.enabled:
                return []
            return await super().dispatch(event_type, data, **kwargs)
        finally:
            self._deliveries.discard(task)

    async def send_test_event(self, webhook_id):
        task = asyncio.current_task()
        self._deliveries.add(task)
        try:
            await secret_call(self._sync)
            if self._closed:
                raise MethodError("unavailable", "outbound webhook owner is closed")
            skipped = next((row for row in self._skipped_targets
                            if row["id"] == webhook_id), None)
            if skipped:
                raise MethodError("unavailable", skipped["reason"])
            return await super().send_test_event(webhook_id)
        finally:
            self._deliveries.discard(task)

    async def close(self):
        if self._closed:
            return
        self._closed = True
        tasks = [task for task in self._deliveries if task is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await super().close()


class IntegrationsService:
    METHODS = METHODS
    READ_METHODS = READ_METHODS

    def __init__(self, settings, *, dispatcher=None, owns_dispatcher=None):
        self.settings = settings
        self.dispatcher = dispatcher
        self._owns_dispatcher = (dispatcher is None if owns_dispatcher is None else owns_dispatcher)
        self._closed = False
        self._lock = asyncio.Lock()

    def _owner(self):
        if self._closed:
            raise MethodError("unavailable", "outbound integration service is closed")
        if self.dispatcher is not None:
            self.dispatcher.get_status()
            return self.dispatcher
        owner = ProfileOutboundWebhookDispatcher(
            lambda: self.settings.config, secrets=self.settings.secrets)
        owner.get_status()
        self.dispatcher = owner
        return owner

    async def close(self):
        async with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._owns_dispatcher and self.dispatcher is not None:
                await self.dispatcher.close()

    async def handle(self, method: str, params: dict) -> dict:
        if method not in METHODS:
            raise MethodError("not_found", "unknown integration method")
        if not isinstance(params, dict):
            raise MethodError("bad_request", "params must be an object")
        if method == "integrations.email.get":
            email = self.settings.config.email
            return {
                "enabled": email.enabled, "tls_verify": email.tls_verify,
                "smtp": {key: value for key, value in email.smtp.model_dump().items()
                         if key != "password"},
                "imap": {key: value for key, value in email.imap.model_dump().items()
                         if key != "password"},
            }
        async with self._lock:
            dispatcher = await secret_call(self._owner)
            if method == "webhooks.outbound.list":
                return await secret_call(dispatcher.get_status)
            if method == "webhooks.outbound.test":
                ident = self._identifier(params)
                if "expected_revision" in params:
                    await secret_call(self._check_test_revision, params)
                # The public owner handles qualification, shutdown and statistics.
                # No settings/file lock spans HTTP. A concurrent edit after the
                # revision check may be adopted before the owner selects the ID.
                result = await dispatcher.send_test_event(ident)
                if result is None:
                    raise MethodError("not_found", "webhook not found")
                return result.to_dict()
            # Keep keyring writes, config persistence, adoption and rollback in
            # one settled worker transaction. Cancellation cannot release the
            # service gate with an unfinished signing-key write behind it.
            return await secret_call(self._mutate, dispatcher, method, params)

    def _check_test_revision(self, params):
        expected = params.get("expected_revision")
        if not isinstance(expected, str) or not expected:
            raise MethodError("bad_request", "expected_revision is required")
        with self.settings._lock, _config_file_lock(self.settings.paths.config_file):
            self.settings._check_revision(expected)

    @staticmethod
    def _identifier(params):
        ident = params.get("id")
        if not isinstance(ident, str) or not ident:
            raise MethodError("bad_request", "id is required")
        return ident

    @staticmethod
    def _validate(params, *, updating):
        for field in ("enabled", "scrub_secrets", "verify_ssl"):
            if field in params and not (updating and params[field] is None):
                if type(params[field]) is not bool:
                    raise MethodError("bad_request", f"{field} must be a boolean")
        for field in ("name", "url", "secret"):
            if field in params and not (updating and params[field] is None):
                if not isinstance(params[field], str):
                    raise MethodError("bad_request", f"{field} must be a string")
        # Preserve POST route's stricter name limit, while PUT uses the owner.
        if not updating:
            if len(params.get("name", "")) > 100:
                raise MethodError("bad_request", "name exceeds maximum length of 100")
        if isinstance(params.get("url"), str) and len(params["url"]) > 2048:
            raise MethodError("bad_request", "url exceeds maximum length (2048 chars)")

    def _saved_rows(self):
        """Read desired state, not rejected/stale boot state, before editing a row.

        Each row as the next start reads it, and as the file spells it. Never adopt a saved
        rejected row here; it remains desired state only.
        """
        if not hasattr(self.settings, "paths"):
            # In-memory settings owners have no separate durable document.
            live = deepcopy(self.settings.config.outbound_webhooks.targets)
            return live, [{}] * len(live)
        try:
            document, _ = _load_document(self.settings.paths.config_file)
            section = document.get("outbound_webhooks", {})
            if not isinstance(section, dict):
                raise ValueError("invalid outbound webhook section")
            values = section.get("targets", [])
            if not isinstance(values, list):
                raise ValueError("invalid outbound webhook targets")
            rows = [OutboundWebhookTarget.model_validate(resolve_submitted(value))
                    for value in values]
            if any(row.secret or urlparse(row.url).username is not None for row in rows):
                raise ValueError("saved credentials require keyring storage")
            return rows, values
        except Exception:
            raise MethodError("unavailable", "could not read outbound webhook targets") from None

    @staticmethod
    def _row(target):
        """A target as a row: its signing key and its sign-in are in the keyring alone."""
        url = _public_url(target.url)
        return {field: getattr(target, field) for field in ("id", "created_at", *_FIELDS)} | {
            "url": url, "secret": "", "name": "" if target.name == _name_for(url) else target.name,
            "signing_key_stored": bool(target.secret),
            "private_url_stored": urlparse(target.url).username is not None,
        }

    def _edited_rows(self, original, spelled, candidate, ident, place, *,
                     deleting, given, private):
        """Every row and target after the edit, by place what the file has to change, a new row.

        As in Odin, a save writes what it changes, as typed, and nothing else: not what the form
        only sends back, and no other row. With one exception: the keyring knows a webhook by its
        ID. One that has an entry there gets its ID written, if that was made from its place and
        address so far, because either can change. One whose entry was not found is left as it
        is, for when its ID, its address or the keyring is back. Only without any ID in the file
        it gets the present one when this edit moves it, or that would be gone.
        """
        rows, live, edits, added = [], [], {}, None
        for index, (row, key) in enumerate(zip(original, _runtime_ids(original))):
            if deleting and index == place:
                continue
            target, edit = candidate.get(key), {}
            now = (row.model_dump() if target is None else self._row(target)) | {"id": key}
            if index == place:
                for field, item in (given | {field: now[field] for field in _MARKERS}).items():
                    item = keep_placeholders(item, now[field])
                    if item != getattr(row, field) or (field == "url" and private):
                        # The events that stay keep their references.
                        edit[field] = item if field != "events" else as_saved(
                            spelled[index].get(field), item)
            stored = any(now[field] is not False for field in _MARKERS)
            moved = not (row.id or spelled[index].get("id")) and (
                _runtime_id(row, len(rows)) != key)
            if row.id != key and ("url" in edit or stored and (target is not None or moved)):
                edit["id"] = key
            rows.append(row.model_copy(update={field: now[field] for field in edit}))
            live.append(target)
            if edit:
                edits[index] = edit
        if place is None and not deleting:
            live.append(candidate.get(ident))
            row = self._row(live[-1])
            rows.append(OutboundWebhookTarget(**row))
            added = row | {field: keep_placeholders(item, row[field])
                           for field, item in given.items()}
        targets = {}
        for key, row, target in zip(_runtime_ids(rows), rows, live):
            if target is not None:
                # Adopted as the next start reads the row.
                target.id, target.name = key, row.name or _name_for(row.url)
                targets[key] = target
        return rows, targets, edits, added

    def _apply_targets(self, dispatcher, targets):
        """Owner adoption seam: persistence has already succeeded."""
        dispatcher._webhooks = targets

    def _mutate(self, dispatcher, method, params):
        with getattr(dispatcher, "_target_lock", nullcontext()):
            sync = getattr(dispatcher, "_sync", None)
            if callable(sync):
                sync()
            return self._mutate_locked(dispatcher, method, params)

    def _mutate_locked(self, dispatcher, method, params):
        try:
            revision = self.settings.revision
        except Exception:
            raise MethodError("unavailable", "could not read outbound webhook targets") from None
        expected = params.get("expected_revision", revision)
        if expected is not None and expected != revision:
            raise MethodError("stale_binding", "settings revision changed", "stale_binding")
        deleting = method == "webhooks.outbound.delete"
        updating = "id" in params
        ident = self._identifier(params) if deleting or updating else None
        given = {}
        if not deleting:
            typed = {field: params[field] for field in _REFERENCES if params.get(field) is not None}
            try:
                params = {**params, **resolve_submitted(typed)}
            except ValueError:
                raise MethodError(
                    "bad_request", "The webhook names an environment variable that is not set",
                ) from None
            shown = dispatcher.get(ident) if updating else None
            if shown is not None and typed.get("name") == shown.name:
                # A form sends back the name it shows, also an address standing in for one.
                typed.pop("name")
                params["name"] = None
            self._validate(params, updating=updating)
            given = {field: params[field] for field in ("enabled", "scrub_secrets", "verify_ssl")
                     if params.get(field) is not None} | typed
        candidate = OutboundWebhookDispatcher()
        candidate._webhooks = deepcopy(dispatcher._webhooks)
        try:
            if deleting:
                result = candidate.unregister(ident)
            elif updating:
                result = candidate.update(ident, **{key: params.get(key) for key in _FIELDS})
            else:
                name = params.get("name", "")
                url = params.get("url", "")
                result = candidate.register(
                    name=name, url=url,
                    secret=params.get("secret", ""), events=params.get("events"),
                    enabled=params.get("enabled", True),
                    scrub_secrets=params.get("scrub_secrets", True),
                    verify_ssl=params.get("verify_ssl", True),
                )
                result.name = name or _name_for(url)
                ident = result.id
        except ValueError as error:
            # The dispatcher's reason (an unknown event, a blocked address) says what
            # to fix; its messages never echo the URL or the secret.
            raise MethodError("bad_request", refusal_reason(
                error, "invalid webhook configuration")) from None
        except TypeError:
            raise MethodError("bad_request", "invalid webhook configuration") from None
        if result is None or result is False:
            raise MethodError("not_found", "webhook not found")
        original, spelled = self._saved_rows()
        ids = _runtime_ids(original)
        place = ids.index(ident) if ident in ids else None
        address, private = given.get("url"), False
        if address:
            try:
                given["url"] = address_in_file(address, _public_url)
            except ValueError:
                raise MethodError(
                    "bad_request", "This address uses a variable that also holds its sign-in. "
                    "Enter the address itself; the sign-in goes to the keyring",
                ) from None
            private = urlparse(result.url).username is not None
        rows, targets, edits, added = self._edited_rows(
            original, spelled, candidate, ident, place,
            deleting=deleting, given=given, private=private)
        before = original[place] if place is not None else OutboundWebhookTarget(
            signing_key_stored=False, private_url_stored=False)
        # What this edit says about the keyring, where that has or gets an entry.
        desired_secrets = {}
        if deleting or params.get("secret") is not None:
            key = "" if deleting else result.secret
            if key or before.signing_key_stored is not False:
                desired_secrets[_secret_name(ident)] = key
        if deleting or address:
            if private or before.private_url_stored is not False:
                desired_secrets[_url_secret_name(ident)] = address if private else ""
        durable = hasattr(self.settings, "paths")
        snapshot = self.settings._snapshot() if durable else None
        previous_targets = deepcopy(dispatcher._webhooks)
        previous_secrets = {}
        changed_secrets = []
        persisted = False
        try:
            for key, value in desired_secrets.items():
                previous_secrets[key] = self.settings.secrets.get(key)
                if (previous_secrets[key] or "") == value:
                    continue
                # Include the key before writing: a backend can fail after effect.
                changed_secrets.append(key)
                if value:
                    outcome = self.settings.secrets.set(key, value)
                else:
                    outcome = self.settings.secrets.clear(key)
                if outcome is False:
                    raise RuntimeError("keyring write failed")
            self.settings.save_changes(
                [(_TARGET_PATH, [row.model_dump() for row in rows])],
                # Also without an expectation of its own: a place is one in the file read above.
                method=method, expected_revision=revision,
                write=partial(
                    write_rows, self.settings.paths.config_file, edits, added,
                    place if deleting else None,
                ) if durable else None,
            )
            persisted = True
            if self._apply_targets(dispatcher, targets) is False:
                raise RuntimeError("owner rejected adoption")
        except Exception as exc:
            rollback_failed = False
            if persisted:
                try:
                    self.settings.save_changes(
                        [(_TARGET_PATH, [row.model_dump() for row in original])],
                        method=method, expected_revision=self.settings.revision,
                        write=partial(self.settings._restore, snapshot) if durable else None,
                    )
                except Exception:
                    rollback_failed = True
                dispatcher._webhooks = previous_targets
            for key in reversed(changed_secrets):
                try:
                    if previous_secrets[key] is None:
                        outcome = self.settings.secrets.clear(key)
                    else:
                        outcome = self.settings.secrets.set(key, previous_secrets[key])
                    if outcome is False:
                        raise RuntimeError("keyring rollback failed")
                except Exception:
                    rollback_failed = True
            if rollback_failed:
                raise MethodError(
                    "unavailable", "outbound webhook rollback failed", "outcome_unknown",
                ) from None
            if isinstance(exc, MethodError):
                raise
            raise MethodError("unavailable", "could not save outbound webhook targets") from None
        if deleting:
            return {"status": "deleted", "webhook_id": ident}
        # This answer is kept on disk, so it has a ``${VAR}`` as the file does, not its value.
        written = added or as_saved(
            spelled[place], rows[place].model_dump(), text_only=True) | edits.get(place, {})
        return result.to_dict() | {field: written[field] for field in _REFERENCES} | {
            "name": written["name"] or _name_for(written["url"])}
