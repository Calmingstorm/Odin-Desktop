"""Odin 4.41.0's tests/test_email_client_paths.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from src.tools import email_client as ec


class _FakeIMAP:
    """Minimal imaplib.IMAP4_SSL stand-in — no socket, records logout."""

    def __init__(self, *, search=("OK", [b""]), fetch_map=None):
        self._search = search
        self._fetch_map = fetch_map or {}
        self.logged_out = False

    def login(self, user, password):
        return ("OK", [b"ok"])

    def select(self, folder, readonly=False):
        return ("OK", [b"1"])

    def uid(self, command, *args):
        if command == "SEARCH":
            return self._search
        # FETCH
        uid = args[0]
        return self._fetch_map.get(uid, ("NO", [None]))

    def logout(self):
        self.logged_out = True


def _imap_patch(fake):
    return patch("imaplib.IMAP4_SSL", return_value=fake)


class _RefusingIMAP(_FakeIMAP):
    """A server that refuses the folder: imaplib returns ("NO", [...]) from SELECT."""

    def __init__(self, reply=(b"[NONEXISTENT] Unknown Mailbox: Sent (Failure)",)):
        super().__init__()
        self.reply = list(reply)
        self.selected = []
        self.uid_calls = 0

    def select(self, folder, readonly=False):
        self.selected.append((folder, readonly))
        return ("NO", self.reply)

    def uid(self, command, *args):
        self.uid_calls += 1
        return ("BAD", [b"Command received in Invalid state"])


_CONN = dict(imap_host="imap.example.com", imap_port=993, username="u", password="p")


class TestFolderSelection:
    """#867: a refused SELECT names the folder; folder names are quoted for IMAP."""

    @pytest.mark.parametrize("call", [
        lambda: ec.search_email(query="ALL", folder="Sent", **_CONN),
        lambda: ec.read_email(uid="1", folder="Sent", **_CONN),
        lambda: ec.list_recent(folder="Sent", **_CONN),
    ])
    def test_refused_folder_is_reported_before_any_search_or_fetch(self, call):
        fake = _RefusingIMAP()
        with _imap_patch(fake), pytest.raises(RuntimeError) as raised:
            call()
        assert str(raised.value) == (
            "IMAP could not open folder 'Sent': [NONEXISTENT] Unknown Mailbox: Sent (Failure)")
        assert fake.uid_calls == 0 and fake.logged_out
        assert fake.selected == [('"Sent"', True)]

    def test_folder_quotes_and_backslashes_are_escaped(self):
        fake = _FakeIMAP()
        with _imap_patch(fake), patch.object(fake, "select", wraps=fake.select) as spy:
            ec.list_recent(folder='Projects/"Q4" \\ archive', **_CONN)
        spy.assert_called_once_with('"Projects/\\"Q4\\" \\\\ archive"', readonly=True)

    @pytest.mark.parametrize("folder", ["INBOX\r\nA1 LOGOUT", "Sent\n", "Sent\x00"])
    def test_line_breaks_in_a_folder_name_are_refused(self, folder):
        fake = _RefusingIMAP()
        with _imap_patch(fake), pytest.raises(RuntimeError, match="line breaks"):
            ec.list_recent(folder=folder, **_CONN)
        assert fake.selected == []

    def test_a_server_reply_that_echoes_the_password_is_redacted(self):
        fake = _RefusingIMAP(reply=(b"Mailbox unavailable for user u / p4ss-word-123",))
        with _imap_patch(fake), pytest.raises(RuntimeError) as raised:
            ec.list_recent(folder="Sent", **{**_CONN, "password": "p4ss-word-123"})
        assert "p4ss-word-123" not in str(raised.value)
        assert "[REDACTED]" in str(raised.value)
