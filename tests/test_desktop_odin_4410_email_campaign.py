"""Odin 4.41.0's tests/test_email_campaign.py: the cases his 4.37.0 to 4.41.0 changed or added."""

import ssl
from unittest.mock import MagicMock, patch

import pytest

from src.tools import email_client as ec


@pytest.mark.parametrize("verify", [True, False])
@pytest.mark.parametrize("action,extra", [
    (ec.search_email, {"query": "ALL"}),
    (ec.read_email, {"uid": "1"}),
    (ec.list_recent, {}),
])
def test_all_imap_paths_receive_explicit_tls_context(verify, action, extra):
    conn = MagicMock()
    conn.select.return_value = ("OK", [b"1"])  # imaplib's real SELECT reply shape
    conn.uid.return_value = ("OK", [b""])
    with patch.object(ec.imaplib, "IMAP4_SSL", return_value=conn) as ctor:
        try:
            action(imap_host="mail.example", imap_port=993, username="test",
                   password="dummy", tls_verify=verify, **extra)
        except ValueError:  # empty FETCH is expected for read
            pass
    context = ctor.call_args.kwargs["ssl_context"]
    assert context.check_hostname is verify
    assert context.verify_mode == (ssl.CERT_REQUIRED if verify else ssl.CERT_NONE)
