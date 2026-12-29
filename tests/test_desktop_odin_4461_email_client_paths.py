"""HTML body expectations from Odin 4.46.1, beside the retained original suite."""

import email as email_lib
import email.mime.multipart
import email.mime.text

from src.tools import email_client as ec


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
