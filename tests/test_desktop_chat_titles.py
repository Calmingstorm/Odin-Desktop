"""Exercise auto-titles through the Desktop journal without a provider or live profile."""
import tempfile
import unittest
from pathlib import Path

from src.desktop.commands import JournalStore
from src.desktop.conversations import ConversationStore
from src.desktop.events import EventJournal
from src.desktop.transcript import TranscriptStore


class ChatTitleTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        journal = JournalStore(root / "test" / "journal.sqlite3", "title-tests")
        self.addCleanup(journal.close)
        self.events = EventJournal(journal)
        self.chats = ConversationStore(journal, self.events)
        self.transcript = TranscriptStore(journal, self.events, self.chats)

    def test_title_reaches_events_list_and_snapshot(self):
        for text, expected in (
            ("Can you fix the ChatGPT model picker?", "Fix the ChatGPT model picker"),
            ("Please check the 2-step setup\non Windows 11", "Check the 2-step setup on Windows 11"),
            ("Hey Odin. Compare GPT-5.2 and Codex", "Compare GPT-5.2 and Codex"),
            ("Review the GitHub project: fix scrolling", "Review the GitHub project"),
            ('Please change the "New chat" button (on Windows)',
             "Change the New chat button on Windows"),
        ):
            with self.subTest(text=text):
                cid = self.chats.create("New chat")["conversation"]["id"]
                self.transcript.commit(cid, "user", text)
                event = self.events.between("0")[-1]
                self.assertEqual(event["type"], "conversation.updated")
                self.assertEqual(event["payload"]["conversation"]["title"], expected)
                self.assertNotIn("_title_pending", event["payload"]["conversation"])
                self.transcript.commit(cid, "user", "Do something else")
                self.assertEqual(self.transcript.snapshot(cid)["conversation"]["title"], expected)
                listed = next(c for c in self.chats.list()["items"] if c["id"] == cid)
                self.assertEqual(listed["title"], expected)

    def test_wait_for_a_topic_but_respect_a_manual_default(self):
        for opener in ("", "Hello", "Can you help me?", "Hey Odin!"):
            with self.subTest(opener=opener):
                cid = self.chats.create()["conversation"]["id"]
                self.transcript.commit(cid, "user", opener, attachments=[] if opener else [{}])
                self.transcript.commit(cid, "assistant", "What would you like to do?")
                self.assertEqual(self.chats.get(cid)["title"], "Chat")
                self.transcript.commit(cid, "user", "Please plan the release")
                self.assertEqual(self.chats.get(cid)["title"], "Plan the release")
        cid = self.chats.create()["conversation"]["id"]
        self.transcript.commit(cid, "user", "Hello")
        self.chats.update(cid, self.chats.get(cid)["rev"], title="New chat")
        self.transcript.commit(cid, "user", "Plan the release")
        self.assertEqual(self.chats.get(cid)["title"], "New chat")

    def test_blocked_messages_never_fall_back_to_later_prose(self):
        for opener in ("Review this\nMy password is hidden", "Get-Process Odin", "git status",
                       "Read example.org", "Check the logs\nrm -rf /tmp/foo", "Verify 123456",
                       "My code is 1234", "Check the server at 10.1.1.1",
                       "Check this output\n  cat private", "Your 1234 code"):
            with self.subTest(opener=opener):
                cid = self.chats.create()["conversation"]["id"]
                self.transcript.commit(cid, "user", opener)
                self.transcript.commit(cid, "user", "Plan the release")
                self.assertEqual(self.chats.get(cid)["title"], "Chat")
