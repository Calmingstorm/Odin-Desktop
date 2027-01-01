"""Exercise auto-titles through the Desktop journal without a provider or live profile."""
import tempfile
import unittest
from pathlib import Path

from src.desktop.commands import JournalStore
from src.desktop.conversations import ConversationError, ConversationStore, _short_title
from src.desktop.events import EventJournal
from src.desktop.transcript import TranscriptStore


class ShortTitleTests(unittest.TestCase):
    def test_private_openers_do_not_put_values_or_link_paths_in_the_sidebar(self):
        for text, expected in (
            ('Open example.org/invite/private?ref=abc', 'Open example.org'),
            ('Read //example.org/s/private', 'Read example.org'),
            ('Check sk-proj-' + 'aB_2-' * 28 + ' for errors', 'Check for errors'),
            ('Check github_pat_' + 'abcd_' * 16 + ' for errors', 'Check for errors'),
            ('Sign into NAS with password hunter2', 'Sign into NAS'),
            ('My password for the NAS is hunter2', 'Private message'),
            ('Use --password hunter2', 'Use'),
            ('My API key is hunter2', 'Private message'),
            ('Use access_token=hidden', 'Use'),
            ('SSH with pwd: hidden', 'SSH'),
            ('Check my password manager', 'Check my password manager'),
            ('Explain password hashing', 'Explain password hashing'),
            ('Use --password swordfish', 'Use'),
            ('Use password someValue', 'Use'),
            ('Use password swordfish', 'Use password swordfish'),
            ('My code: A12Q', 'Private message'),
            ('My code is swordfish', 'Private message'),
            ('Mein Passwort ist geheim', 'Private message'),
            ('Mein Passwort ist falsch', 'Mein Passwort ist falsch'),
            ('Fix the password field on the login page',
             'Fix the password field on the login page'),
            ('Add token refresh to the login', 'Add token refresh to the login'),
            ('Why does the token expire after an hour?', 'Why does the token expire after an hour'),
            ('Rotate the API key of the weather service',
             'Rotate the API key of the weather service'),
            ('Write a password generator in Python', 'Write a password generator in Python'),
            ('Set up password login for SSH', 'Set up password login for SSH'),
            ('Explain how a token bucket works', 'Explain how a token bucket works'),
            ('Passwort für das WLAN ändern', 'Passwort für das WLAN ändern'),
            ('The code is slow, make it faster', 'The code is slow, make it faster'),
            ('The password is wrong, what now?', 'The password is wrong, what now'),
            ('The token is expired, log in again', 'The token is expired, log in again'),
            ('Code: a small game in Rust', 'A small game in Rust'),
            ('Review the code: it has a memory leak', 'Review the code'),
        ):
            with self.subTest(text=text[:16]):
                self.assertEqual(_short_title(text), expected)

    def test_everyday_openers(self):
        for text, expected in (
            ("Hey Odin, good morning", None),
            ("hi", None),
            ("Good evening", None),
            ("What's up?", "What's up"),
            ("Can you check how the home server is doing and tell me if anything needs attention?",
             "Check how the home server is doing"),
            ("Check my server", "Check my server"),
            ("can you look at why plex is buffering on the tv",
             "Look at why plex is buffering on the tv"),
            ("Restart plex on the server please", "Restart plex on the server"),
            ("Please run the tests in ~/projects/app and fix what fails",
             "Run the tests in ~/projects/app"),
            ("run the nightly backup now", "Run the nightly backup now"),
            ("Update all docker containers on server-2",
             "Update all docker containers on server-2"),
            ("ssh into the server and check disk space",
             "Ssh into the server and check disk space"),
            ("What's the weather tomorrow in Springfield?",
             "What's the weather tomorrow in Springfield"),
            ("Write me a python script that renames all photos by date",
             "Write me a python script"),
            ("git pull the latest master and tell me what changed", "Git pull the latest master"),
            ("Why does my npm install fail with EACCES?",
             "Why does my npm install fail with EACCES"),
            ("Summarize this PDF for me", "Summarize this PDF for me"),
            ("make me a picture of a raven over a fjord",
             "Make me a picture of a raven over a fjord"),
            ("Set a reminder for 5pm to call mom", "Set a reminder for 5pm to call mom"),
            ("Remind me tomorrow at 9 to take out the trash",
             "Remind me tomorrow at 9 to take out the trash"),
            ("What is the difference between RAID 5 and RAID 6?",
             "What is the difference between RAID 5 and RAID 6"),
            ("Help me plan a 3 day trip to Chicago", "Plan a 3 day trip to Chicago"),
            ("Fix the login bug on my website", "Fix the login bug on my website"),
            ("Explain how OAuth tokens work", "Explain how OAuth tokens work"),
            ("Generate an API key for the new service", "Generate an API key for the new service"),
            ("Set up a minecraft server with 8gb ram", "Set up a minecraft server with 8gb ram"),
            ("My PC keeps freezing when I open Chrome, can you look at the logs?",
             "My PC keeps freezing when I open Chrome"),
            ("How much did I spend on AWS last month?", "How much did I spend on AWS last month"),
            ("Find all files larger than 1GB on my desktop",
             "Find all files larger than 1GB on my desktop"),
            ("install htop on the macbook", "Install htop on the macbook"),
            ("compare these two configs & tell me which is better", "Compare these two configs"),
            ("what's eating my RAM?", "What's eating my RAM"),
            ("Look at https://github.com/foo/bar/issues/12 and tell me what you think",
             "Look at github.com"),
            ("Convert video.mkv to mp4", "Convert video.mkv to mp4"),
            ("Kannst du bitte prüfen, ob das Backup gelaufen ist?",
             "Prüfen, ob das Backup gelaufen ist"),
            ("Is the server up?", "Is the server up"),
            ("Create a budget spreadsheet for 2027", "Create a budget spreadsheet for 2027"),
            ("tell me a joke", "Tell me a joke"),
            ("Thanks!", None),
            ("ok do it", "Ok do it"),
        ):
            with self.subTest(text=text):
                self.assertEqual(_short_title(text), expected)

    def test_leading_markup_and_sites_are_not_sentence_starts(self):
        for text, expected in (
            ("1. check disk\n2. check memory", "Check disk"),
            ("1) check disk", "Check disk"),
            ("- item one", "Item one"),
            ("* please run the tests", "Run the tests"),
            ("# check the build", "Check the build"),
            ("> ### 2. Hi Odin, check disk", "Check disk"),
            (">quoted text", "Quoted text"),
            ("1.2 release notes", "1.2 release notes"),
            ("https://www.youtube.com/watch?v=123 summarize this video",
             "youtube.com summarize this video"),
            ("- Please https://EXAMPLE.org/private", "example.org"),
            ("www.example.org/docs", "example.org"),
        ):
            with self.subTest(text=text):
                self.assertEqual(_short_title(text), expected)

    def test_topic_boundaries_and_fallbacks(self):
        for text, expected in (
            ("\n---\nHi Odin!\nPlease check disk space.\nOther context", "Check disk space"),
            ("Guten Morgen, Odin! Könntest du mir bitte helfen?", "Helfen"),
            ("Can you help me?", "Help me"),
            ("Backup", "Backup"),
            ("Question: how do I mount the NAS?", "How do I mount the NAS"),
            ("Hey Odin, quick question - which port does Plex use?",
             "Which port does Plex use"),
            ("Bug report: the app crashes", "The app crashes"),
            ("Question: password: hunter2", "Question"),
            ("Problem: my password is hunter2", "Private message"),
            ("WiFi-password is hunter2", "WiFi"),
            ("Problem solved", "Problem solved"),
            ("bug-fix for the login page", "Bug-fix for the login page"),
            ("Check the shared project folder on the remote server",
             "Check the shared project folder"),
            ("Look through the monthly expense reports on the desktop",
             "Look through the monthly expense reports"),
            ("Compare backups and", "Compare backups"),
            ("a" * 5000, "Pasted text"),
            ("```python\nprint('hello')\n```", "Pasted code"),
            ("def backup():\n    pass", "Pasted code"),
            ("Traceback (most recent call last):\n...", "Pasted log"),
            ("2026-12-30 10:20:30 ERROR connection failed", "Pasted log"),
            ("[ERROR] Service unavailable", "Pasted log"),
            ("Check the logs\n[ERROR] Service unavailable", "Check the logs"),
        ):
            with self.subTest(text=text[:60]):
                self.assertEqual(_short_title(text), expected)

    def test_remove_private_values_before_shortening(self):
        key = "sk-" + "a" * 40
        for text, expected in (
            (f"Check {key} for errors", "Check for errors"),
            (f"Use {key} to replace {key}", "Use to replace"),
            ("Review these credentials password=hidden", "Review these credentials"),
            ('Check token="private value"', "Check"),
            ("My password is private", "Private message"),
            ("Hi Odin, my password is private", "Private message"),
            (f"Hallo Odin, {key}", "Private message"),
            ("Authorization: Bearer private", "Private message"),
            ("Verify code 123456", "Verify"),
            (key, "Private message"),
            ("Visit https://user:private@www.example.org:8443/private?key=hidden#page",
             "Visit example.org"),
            ("Read www.example.org/private", "Read example.org"),
            ("Read https://[oops/private", "Read link"),
        ):
            with self.subTest(text=text):
                self.assertEqual(_short_title(text), expected)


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
            ("Please check the 2-step setup\non Windows 11", "Check the 2-step setup"),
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

    def test_full_size_pastes_use_the_first_line_with_words(self):
        background = 'Die Zahlen sind gestiegen. Der Anteil ist 10% und 1 + 1 = 2.\n' * 200
        first = 'Please compare the quarterly results. '
        context = 'More notes. ' * 3000
        for text, expected in (
            (background + '\nBitte vergleiche die beiden Berichte.\nVielen Dank.',
             'Die Zahlen sind gestiegen'),
            (background + 'Could you check the totals?', 'Die Zahlen sind gestiegen'),
            ((first + context)[:32_000], 'Compare the quarterly results'),
            ('Compare the 10% increase.\n' + background, 'Compare the 10% increase'),
        ):
            with self.subTest(expected=expected):
                cid = self.chats.create('New chat')['conversation']['id']
                self.transcript.commit(cid, 'user', text)
                self.assertEqual(self.chats.get(cid)['title'], expected)
                event = self.events.between('0')[-1]
                self.assertEqual(event['payload']['conversation']['title'], expected)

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

    def test_explicit_generation_waits_for_a_topic_and_uses_the_same_scrubber(self):
        cid = self.chats.create('New chat')['conversation']['id']
        self.transcript.commit(cid, 'user', 'Thank you!')
        before = self.chats.get(cid)
        cursor = self.events.high
        with self.assertRaisesRegex(ConversationError, 'Use Rename'):
            self.chats.update(cid, before['rev'], generate_title=True)
        self.assertEqual(self.chats.get(cid), before)
        self.assertEqual(self.events.high, cursor)
        text = 'Please explain the results password=hidden\nMy password is hidden'
        self.transcript.commit(cid, 'user', text)
        auto = self.chats.get(cid)
        self.assertEqual(auto['title'], 'Explain the results')
        renamed = self.chats.update(cid, auto['rev'], title='Chat')['conversation']
        explicit = self.chats.update(cid, renamed['rev'], generate_title=True)['conversation']
        self.assertEqual(explicit['title'], auto['title'])

    def test_rename_in_previous_version_survives_return_to_new_version(self):
        cid = self.chats.create('New chat')['conversation']['id']
        self.transcript.commit(cid, 'user', 'Hello')
        # 1.14.1 updates the record in place and preserves unknown fields.
        record = self.chats._record(cid)
        record.update(title='My chosen name', rev=record['rev'] + 1)
        self.chats._write(record)
        self.transcript.commit(cid, 'user', 'Can you check my backups?')
        self.assertEqual(self.chats.get(cid)['title'], 'My chosen name')

    def test_wait_for_a_topic_but_respect_a_manual_default(self):
        for opener in ("", "Hello", "Hey Odin, good morning", "Hey Odin!", "Vielen Dank!",
                       "Thanks!", "Guten Abend!"):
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
