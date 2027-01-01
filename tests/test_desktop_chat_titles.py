"""Exercise auto-titles through the Desktop journal without a provider or live profile."""
import tempfile
import unittest
from pathlib import Path

from src.desktop.commands import JournalStore
from src.desktop.conversations import ConversationError, ConversationStore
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

    def test_full_size_pastes_use_the_request_not_the_background(self):
        background = 'Die Zahlen sind gestiegen. Der Anteil ist 10% und 1 + 1 = 2.\n' * 200
        first = 'Please compare the quarterly results. '
        context = 'More notes. ' * 3000
        for text, expected in (
            (background + '\nBitte vergleiche die beiden Berichte.\nVielen Dank.',
             'Vergleiche die beiden Berichte'),
            (background + 'Could you check the totals?', 'Check the totals'),
            ((first + context)[:32_000], 'Compare the quarterly results'),
            ('Compare the 10% increase.\n' + background, 'Compare the 10% increase'),
        ):
            with self.subTest(expected=expected):
                cid = self.chats.create('New chat')['conversation']['id']
                self.transcript.commit(cid, 'user', text)
                self.assertEqual(self.chats.get(cid)['title'], expected)
                self.assertEqual(self.events.between('0')[-1]['payload']['conversation']['title'], expected)

    def test_explicit_generation_uses_the_opener_and_respects_revisions(self):
        legacy = self.chats.create('New chat')['conversation']
        self.chats._write(legacy)  # No pending flag in older profiles.
        cid = legacy['id']
        self.transcript.commit(cid, 'user', 'Hallo Odin!')
        self.transcript.commit(cid, 'assistant', 'A different subject')
        self.transcript.commit(cid, 'user', 'Please explain the results. ' + 'More notes. ' * 1000)
        self.transcript.commit(cid, 'user', 'Discuss a different subject')
        current = self.chats.get(cid)
        self.assertEqual(current['title'], 'New chat')
        params = dict(id=cid, expected_rev=current['rev'], generate_title=True)
        generated = self.chats.handle('conversations.update', params)['conversation']
        self.assertEqual(generated['title'], 'Explain the results')
        self.assertEqual(generated['rev'], current['rev'] + 1)
        self.assertEqual(generated['unread'], current['unread'])
        self.assertEqual(self.events.between('0')[-1]['payload']['conversation'], generated)
        self.chats.update(cid, generated['rev'], title='Keep this name')
        with self.assertRaises(ConversationError) as stale:
            self.chats.handle('conversations.update', params)
        self.assertEqual(stale.exception.code, 'stale_binding')
        with self.assertRaises(ConversationError):
            self.chats.update(cid, self.chats.get(cid)['rev'], generate_title=True)
        self.assertEqual(self.chats.get(cid)['title'], 'Keep this name')

    def test_late_private_text_never_titles_even_on_explicit_request(self):
        prefix = 'Please explain the results. ' + 'More background. ' * 850
        for tail in ('My password is hidden', 'git status', 'Read example.org',
                     'Get-Process Odin', 'rm -rf /tmp/foo', 'Verify code 123456',
                     'x=private', 'sk-' + 'a' * 30, 'a' * 32000):
            with self.subTest(tail_length=len(tail)):
                cid = self.chats.create('New chat')['conversation']['id']
                self.transcript.commit(cid, 'user', prefix + '\n' + tail)
                self.transcript.commit(cid, 'user', 'Use this instead')
                before = self.chats.get(cid)
                self.assertEqual(before['title'], 'New chat')
                cursor = self.events.high
                with self.assertRaisesRegex(ConversationError, 'Use Rename'):
                    self.chats.update(cid, before['rev'], generate_title=True)
                self.assertEqual(self.chats.get(cid), before)
                self.assertEqual(self.events.high, cursor)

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
