"""Desktop mail tools and login check against single-use, TLS-only loopback peers."""

import base64
import socket
import ssl
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from ipaddress import ip_address

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from src.config.schema import EmailConfig
from src.desktop.mail import MailLoginService
from src.desktop.paths import ProfilePaths
from src.desktop.secrets import ProfileSecretStore
from src.desktop.settings import SettingsService
from src.tools import email_client
from src.tools.executor import ToolExecutor
from tests.fakes.stdlib import patch_module
from tests.test_desktop_settings import MemoryKeyring, save

HOST = "127.0.0.1"
FOLDER = "Entwürfe & Co"
ACCOUNT = {"host": HOST, "username": "fixture", "password": "dummy"}


@pytest.fixture
def tls(tmp_path, monkeypatch):
    """Trust this test's short-lived certificate without disabling verification."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "mail.invalid")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address(HOST))]), False)
        .sign(key, hashes.SHA256())
    )
    pem = tmp_path / "loopback.pem"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    monkeypatch.setenv("SSL_CERT_FILE", str(pem))
    private = tmp_path / "loopback.key"
    private.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pem, private)
    private.unlink()
    return context


@contextmanager
def _peer(tls, session):
    """Handshake before any greeting. Propagate protocol assertions to the test thread."""
    def serve():
        client, _ = listener.accept()
        with client:
            client.settimeout(5)
            with tls.wrap_socket(client, server_side=True) as conn, conn.makefile("rb") as reader:
                session(reader, conn.sendall)

    with socket.create_server((HOST, 0)) as listener, ThreadPoolExecutor(1) as worker:
        listener.settimeout(5)
        done = worker.submit(serve)
        yield listener.getsockname()[1]
        done.result()


def _line(reader):
    raw = reader.readline(8192)
    assert raw.endswith(b"\r\n") and b"\r" not in raw[:-2], raw
    return raw[:-2]


def _message():
    msg = EmailMessage(policy=policy.SMTP)
    msg["From"] = "shop@example.invalid"
    msg["To"] = "reader@example.invalid"
    msg["Subject"] = "Grüße"
    msg.set_content(
        '<p>Grüße &amp; café</p><div style="display:none">Preview</div>'
        '<blockquote>Quoted</blockquote><a href="https://shop.invalid/item">Item</a>'
        '<script>track()</script>', subtype="html", cte="base64",
    )
    msg.add_attachment(b"file only", maintype="text", subtype="plain", filename="note.txt")
    return msg.as_bytes()


def _imap(reader, send):
    def command():
        return _line(reader).split(b" ", 1)

    def reply(tag, data=b""):
        send(data + tag + b" OK done\r\n")

    send(b"* OK mail.invalid ready\r\n")
    tag, request = command()
    assert request == b"CAPABILITY"
    reply(tag, b"* CAPABILITY IMAP4rev1\r\n")
    tag, request = command()
    assert request == b'LOGIN fixture "dummy"'
    reply(tag)
    tag, request = command()
    assert request == b'EXAMINE "Entw&APw-rfe &- Co"'
    reply(tag, b"* 1 EXISTS\r\n")
    raw = _message()
    tag, request = command()
    if request == b"UID FETCH 7 (RFC822)":
        items = b"RFC822 {%d}\r\n" % len(raw) + raw
    else:
        recent = request == b"UID SEARCH ALL"
        if not recent:
            assert request == b"UID SEARCH CHARSET UTF-8 SUBJECT {7}"
            send(b"+ continue\r\n")
            assert _line(reader) == "Grüße".encode()
        reply(tag, b"* SEARCH 7\r\n")
        tag, request = command()
        fields = b" FLAGS RFC822.SIZE" if recent else b""
        assert request == b"UID FETCH 7 (RFC822.HEADER" + fields + b" BODYSTRUCTURE)"
        header = raw.split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n"
        items = b"RFC822.HEADER {%d}\r\n" % len(header) + header
        if recent:
            items += b" FLAGS (\\Seen) RFC822.SIZE %d" % len(raw)
        items += (
            b' BODYSTRUCTURE (("TEXT" "HTML" ("CHARSET" "UTF-8") NIL NIL "BASE64" 200 3)'
            b'("TEXT" "PLAIN" NIL NIL NIL "BASE64" 12 1 NIL '
            b'("ATTACHMENT" ("FILENAME" "note.txt"))) "MIXED")'
        )
    reply(tag, b"* 1 FETCH (UID 7 " + items + b")\r\n")
    tag, request = command()
    assert request == b"LOGOUT"
    reply(tag, b"* BYE closing\r\n")


@pytest.fixture
def mailbox(tls):
    with _peer(tls, _imap) as port:
        cfg = EmailConfig(enabled=True, connect_timeout_seconds=5, imap={**ACCOUNT, "port": port})
        yield ToolExecutor(email_config=cfg).comms_tools


async def test_search_utf8_literal_in_modified_utf7_folder_marks_file(mailbox):
    result = await mailbox._handle_email_search({"folder": FOLDER, "query": 'SUBJECT "Grüße"'})
    assert "UID 7 |" in result and result.endswith("Grüße [has attachments]")


async def test_recent_marks_file_alongside_size_and_flags(mailbox):
    result = await mailbox._handle_email_list_recent({"folder": FOLDER})
    assert "UID 7 |" in result and "Grüße [has attachments]" in result
    assert result.endswith(" bytes) [\\Seen]")


@pytest.mark.parametrize("links", [False, True])
async def test_read_html_and_attachment_from_rfc822_literal(mailbox, links):
    result = await mailbox._handle_email_read({"folder": FOLDER, "uid": "7", "links": links})
    assert "Attachments: note.txt (9 bytes)" in result and "file only" not in result
    assert "[HTML mail shown as text." in result and "Grüße & café" in result
    assert "<hidden?>Preview</hidden?>" in result and "<blockquote>Quoted</blockquote>" in result
    assert "Item" in result and "<a " not in result and "track()" not in result
    assert ("- Item: https://shop.invalid/item" in result) is links
    assert ("https://" in result) is links
    assert ("use links: true" in result) is not links


@contextmanager
def _smtp(tls, monkeypatch):
    messages = []

    def session(reader, send):
        send(b"220 mail.invalid ready\r\n")
        assert _line(reader).upper().startswith(b"EHLO ")
        send(b"250-mail.invalid\r\n250 AUTH PLAIN\r\n")
        assert _line(reader) == b"AUTH PLAIN " + base64.b64encode(b"\0fixture\0dummy")
        send(b"235 accepted\r\n")
        request = _line(reader).lower()
        if request != b"quit":
            assert request == b"mail from:<sender@example.invalid>"
            send(b"250 OK\r\n")
            for target in (b"to", b"cc", b"blind"):
                assert _line(reader).lower() == b"rcpt to:<" + target + b"@example.invalid>"
                send(b"250 OK\r\n")
            assert _line(reader).lower() == b"data"
            send(b"354 send message\r\n")
            data = bytearray()
            while (line := _line(reader)) != b".":
                data.extend(line.removeprefix(b".") + b"\r\n")
            messages.append(BytesParser(policy=policy.default).parsebytes(bytes(data)))
            send(b"250 accepted\r\n")
            assert _line(reader).lower() == b"quit"
        send(b"221 closing\r\n")

    # Keep port selection and both stdlib transports intact. Redirect only smtplib's
    # TCP dial; no privileged bind, real machine name or external DNS.
    def connect(address, *args, **kwargs):
        assert address == (HOST, 465)
        return socket.create_connection((HOST, port), *args, **kwargs)

    patch_module(monkeypatch, email_client.smtplib, "socket", create_connection=connect,
                 getfqdn=lambda: "mail.invalid")
    monkeypatch.setattr(email_client, "make_msgid", lambda: "<test@mail.invalid>")
    with _peer(tls, session) as port:
        yield messages


async def test_send_implicit_tls_preserves_names_and_envelope(tls, monkeypatch):
    cfg = EmailConfig(enabled=True, connect_timeout_seconds=5, smtp={
        **ACCOUNT, "port": 465, "from_address": "sender@example.invalid",
    })
    tools = ToolExecutor(email_config=cfg).comms_tools
    with _smtp(tls, monkeypatch) as messages:
        result = await tools._handle_email_send({
            "to": ['"Büro, Süd" <to@example.invalid>'], "cc": ["東京 <cc@example.invalid>"],
            "bcc": ["blind@example.invalid"], "reply_to": "Café <reply@example.invalid>",
            "subject": "Grüße", "body": "Résumé",
        })
    assert result.startswith("Email sent successfully.") and "blind@" not in result
    [msg] = messages
    assert msg["Subject"] == "Grüße" and msg.get_body().get_content() == "Résumé"
    assert "Bcc" not in msg
    for field, label, address in (("To", "Büro, Süd", "to"), ("Cc", "東京", "cc"),
                                  ("Reply-To", "Café", "reply")):
        [recipient] = msg[field].addresses
        assert recipient.display_name == label
        assert recipient.addr_spec == f"{address}@example.invalid"


async def test_settings_login_implicit_tls_without_sending(tmp_path, tls, monkeypatch):
    paths = ProfilePaths.from_xdg(home=tmp_path, environ={})
    paths.create_private()
    paths.config_file.write_text("{}\n")
    settings_service = SettingsService(paths, ProfileSecretStore(paths, backend=MemoryKeyring()))
    await save(settings_service, "settings.set", [
        {"path": "email.smtp.host", "value": HOST},
        {"path": "email.smtp.port", "value": 465},
        {"path": "email.smtp.username", "value": ACCOUNT["username"]},
        {"path": "email.connect_timeout_seconds", "value": 5},
    ])
    await settings_service.handle("secrets.set", {
        "path": "email.smtp.password", "value": ACCOUNT["password"],
    })
    settings = SettingsService(settings_service.paths, settings_service.secrets)
    assert settings.hydrate_secrets()
    before = settings.revision
    with _smtp(tls, monkeypatch) as messages:
        result = await MailLoginService(settings).handle(
            "integrations.email.test", {"protocol": "smtp", "expected_revision": before},
        )
    assert result == {"accepted": True}
    assert messages == [] and settings.revision == before
