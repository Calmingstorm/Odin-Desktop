"""SMTP port selection from Odin 4.46.1."""

import ssl
from unittest.mock import patch

import pytest

from src.tools import email_client as ec


@pytest.mark.parametrize("verify", [True, False])
@pytest.mark.parametrize("port,from_the_start", [(465, True), (587, False), (25, False)])
def test_port_465_uses_tls_from_the_start_and_other_ports_starttls(port, from_the_start, verify):
    """#911: a plain connection to port 465 waits for a greeting that never comes."""
    with patch.object(ec.smtplib, "SMTP") as plain, patch.object(ec.smtplib, "SMTP_SSL") as tls:
        used, other = (tls, plain) if from_the_start else (plain, tls)
        server = used.return_value.__enter__.return_value
        server.sendmail.return_value = {}
        result = ec.send_email(smtp_host="mail.example", smtp_port=port, timeout=7,
                               username="test", password="fixture", from_address="a@example",
                               to=["b@example"], subject="subject", body="body", tls_verify=verify)
    assert result["status"] == "sent"
    other.assert_not_called()
    assert used.call_args.args == ("mail.example", port)
    assert used.call_args.kwargs["timeout"] == 7
    assert server.starttls.called is not from_the_start
    asked = used if from_the_start else server.starttls
    context = asked.call_args.kwargs["context"]
    assert context.check_hostname is verify
    assert context.verify_mode == (ssl.CERT_REQUIRED if verify else ssl.CERT_NONE)
    order = [name for name, _, _ in server.method_calls]
    assert order == ([] if from_the_start else ["starttls"]) + ["login", "sendmail"]
