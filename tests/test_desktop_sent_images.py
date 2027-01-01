"""Read only adopted owner images, never unsubmitted, deleted or other-profile data."""
import base64
import sqlite3
import unittest
from contextlib import closing, nullcontext
from types import SimpleNamespace

from src.desktop.artifacts import ResultReadError
from src.desktop.attachments import AttachmentService


class SentImageTests(unittest.TestCase):
    def test_sent_image_scoping_and_pages(self):
        db = self.enterContext(closing(sqlite3.connect(':memory:')))
        db.row_factory = sqlite3.Row
        service = AttachmentService(SimpleNamespace(transaction=lambda: nullcontext(db)),
                                    lambda *_: None, chunk_bytes=4)
        db.execute('CREATE TABLE desktop_requests(request_id,message_id,conversation_id,owner)')
        db.execute('CREATE TABLE desktop_messages(message_id,conversation_id,role)')
        db.execute("INSERT INTO desktop_requests VALUES ('r','m','c','owner')")
        db.execute("INSERT INTO desktop_messages VALUES ('m','c','user')")
        ref = 'a_' + '1' * 32
        db.execute("""INSERT INTO desktop_uploads VALUES
            ('u','client','c','binding','photo.png','image/png',7,7,'committed','digest',?,0)""",
                   (ref,))
        db.executemany("INSERT INTO desktop_upload_chunks VALUES ('u',?,?)",
                       [(0, b'123'), (3, b'4567')])
        read = service.read_sent_image
        with self.assertRaises(ResultReadError):
            read(ref, 0, 4, owner='owner')
        db.execute("INSERT INTO desktop_attachment_adoptions VALUES (?,'r','m',0)", (ref,))
        self.assertEqual(base64.b64decode(read(ref, 2, 4, owner='owner')['data_b64']), b'3456')
        self.assertEqual(read(ref, 6, 4, owner='owner'),
                         {'data_b64': 'Nw==', 'size': 7, 'eof': True})
        with self.assertRaises(ResultReadError):
            read(ref, 0, 4, owner='other')
        with self.assertRaises(ResultReadError):
            read(ref, 0, 4, owner='owner', conversation_id='other')
        with self.assertRaises(ResultReadError):
            read(ref, 0, 5, owner='owner')
        db.execute("UPDATE desktop_uploads SET mime='image/svg+xml'")
        with self.assertRaises(ResultReadError):
            read(ref, 0, 4, owner='owner')
        db.execute("UPDATE desktop_uploads SET mime='image/png'")
        db.execute('DELETE FROM desktop_messages')
        with self.assertRaises(ResultReadError):
            read(ref, 0, 4, owner='owner')
