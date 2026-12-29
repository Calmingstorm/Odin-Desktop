"""HTML bodies and IMAP failure paths beside the retained original suite."""

import email as email_lib
import email.mime.multipart
import email.mime.text
import imaplib
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.tools import email_client as ec


@pytest.fixture
def imap(monkeypatch):
    conn = Mock()
    monkeypatch.setattr(imaplib, "IMAP4_SSL", Mock(return_value=conn))
    return conn


@pytest.mark.parametrize("accepted", [False, True])
def test_imap_login_result_survives_a_broken_logout(imap, accepted):
    account = SimpleNamespace(host="mail.example", port=993, username="reader")
    if not accepted:
        imap.login.side_effect = imaplib.IMAP4.error("refused")
    imap.logout.side_effect = imaplib.IMAP4.abort("closed")
    assert ec.check_mail_login("imap", account, "dummy", 5, True) is accepted
    imap.login.assert_called_once_with("reader", "dummy")
    imap.logout.assert_called_once_with()


@pytest.mark.parametrize("stage", ["login", "select", "fetch", "missing-header"])
def test_listing_does_not_retry_a_lost_connection_or_invent_mail(imap, stage):
    account = dict(imap_host="mail.example", imap_port=993, username="reader", password="dummy")
    imap.select.return_value = ("OK", [b"1"])
    abort = imaplib.IMAP4.abort("connection lost")
    headerless = ("OK", [b"7 (FLAGS (\\Seen))"])
    imap.uid.side_effect = [("OK", [b"7"]), abort if stage == "fetch" else headerless]
    if stage == "login":
        imap.login.side_effect = imaplib.IMAP4.error("refused dummy")
    elif stage == "select":
        imap.select.side_effect = abort
    if stage == "missing-header":
        assert ec.list_recent(**account) == []
    else:
        reason = "refused" if stage == "login" else "connection lost"
        with pytest.raises(RuntimeError, match=f"IMAP list failed: {reason}") as error:
            ec.list_recent(**account)
        assert "dummy" not in str(error.value)
    assert imap.uid.call_count == (2 if stage in {"fetch", "missing-header"} else 0)
    imap.logout.assert_called_once_with()


class TestPureHelpers:
    def test_extract_body_multipart_html_only(self):
        msg = email_lib.message_from_string(
            "Content-Type: multipart/alternative; boundary=b\r\n\r\n"
            "--b\r\nContent-Type: text/html; charset=utf-8\r\n\r\n<p>hi</p>\r\n--b--\r\n")
        assert ec._extract_body(msg, 5000) == "[HTML mail shown as text.]\nhi"

    def test_html_only_body_with_text_attachment_returns_the_html_part(self):
        msg = email_lib.mime.multipart.MIMEMultipart()
        msg.attach(email_lib.mime.text.MIMEText("<p>REAL HTML</p>", "html"))
        attachment = email_lib.mime.text.MIMEText("ATTACHMENT TEXT", "plain")
        attachment.add_header("Content-Disposition", "attachment", filename="notes.txt")
        msg.attach(attachment)
        assert ec._extract_body(msg, 1000) == "[HTML mail shown as text.]\nREAL HTML"
