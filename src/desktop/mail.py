"""Check a saved mail server without sending, reading or saving anything."""

from __future__ import annotations

import asyncio

from ..tools.email_client import check_mail_login
from .management import MethodError
from .secrets import secret_call


class MailLoginService:
    METHODS = frozenset({"integrations.email.test"})
    READ_METHODS = frozenset()  # A login attempt is a journalled external effect.

    def __init__(self, settings):
        self.settings = settings

    def _snapshot(self, revision, use_stored):
        with self.settings._lock:
            if revision != self.settings.revision:
                raise MethodError("stale_binding", "Mail settings changed; refresh before testing",
                                  "stale_binding")
            if use_stored and self.settings._keyring_error:
                raise MethodError("keyring_unavailable", "Unlock the keyring before testing")
            return self.settings.config.email.model_copy(deep=True)

    async def handle(self, method: str, params: dict) -> dict:
        protocol = params.get("protocol")
        draft = params.get("password", "")
        revision = params.get("expected_revision")
        if (method not in self.METHODS
                or set(params) - {"protocol", "password", "expected_revision"}
                or protocol not in ("imap", "smtp") or not isinstance(draft, str)
                or not isinstance(revision, str) or not revision):
            raise MethodError("bad_request", "Expected a mail protocol and settings revision")

        # Never hold a settings lock while DNS, TLS or authentication is pending.
        async with self.settings._async_lock:
            email = await secret_call(self._snapshot, revision, not draft)
        account = getattr(email, protocol)
        password = draft or account.password
        if not password:
            raise MethodError("bad_request", "No password entered or stored")
        accepted = await asyncio.to_thread(
            check_mail_login, protocol, account, password, email.connect_timeout_seconds,
            email.tls_verify,
        )
        return {"accepted": accepted}
