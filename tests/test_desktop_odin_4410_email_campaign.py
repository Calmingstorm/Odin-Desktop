"""Odin 4.41.0's tests/test_email_campaign.py: the cases his 4.37.0 to 4.41.0 changed or added."""

import ssl
from unittest.mock import MagicMock, patch

import pytest

from src.config.schema import EmailConfig
from src.tools import email_client as ec
from src.tools.executor import ToolExecutor
from tests.desktop_adapters.carry_4410 import owned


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


@pytest.mark.parametrize("handler,query", [
    ("_handle_email_search", {"query": "ALL"}),
    ("_handle_email_list_recent", {}),
])
@pytest.mark.parametrize("status", ["OK", "NO", "BAD"])
async def test_real_handlers_distinguish_failed_search_from_verified_empty(
        tmp_path, handler, query, status):
    conn = MagicMock()
    conn.select.return_value = ("OK", [b"1"])  # imaplib's real SELECT reply shape
    conn.uid.return_value = (status, [b""])
    executor = owned(ToolExecutor(email_config=EmailConfig(enabled=True),
                                  memory_path=str(tmp_path / "memory.json")))
    with patch.object(ec.imaplib, "IMAP4_SSL", return_value=conn):
        result = await getattr(executor.comms_tools, handler)(query)
    if status == "OK":
        assert result.startswith("No messages found")
    else:
        assert result.startswith("Error: IMAP")
        assert f"SEARCH returned {status}" in result
    conn.logout.assert_called_once()
