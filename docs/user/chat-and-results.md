# Chat and results

## Start a conversation

1. Open Odin and complete [First run](first-run.md).
2. Choose **New chat** in the sidebar to open the start page. Type in **Message**,
   then choose **Send** or press **Enter**. The conversation starts with that
   message. **Shift+Enter** inserts a newline.
3. Watch the pending message and task state. Sending is not task completion.
   Replies shown as answers are committed replies, not unfinished model drafts.
4. Choose **New chat** for another topic. Each conversation has its own
   history and draft. Several conversations can progress independently; requests
   within one are serialized.

A first message you haven't sent is kept, also when you close the app. There is
one, whichever folder you start from. **New chat** brings it back.

The app opens on your latest conversation. If replies arrived while you were
away, or a first message is still unsent, it opens on the start page instead.
**While you were away** lists the conversations with unread replies and the ones
Odin is working in. Choose one to open it, or **Mark all as read**.

Odin names a new conversation after its first topic, on your computer and
without an extra model request. A greeting, a thank-you or a file without text
waits for a topic. A pasted log or code gets a plain title such as **Pasted log**.
Passwords and keys it recognizes stay out of the title.

For an existing **New chat** or **Chat**, choose **⋯ → Generate title** to try
again using the original opening message. Use **⋯ → Rename…** to choose your
own title. Odin won't automatically replace a manual title, even **New chat**.

**Message** starts at one line and grows with wrapping and inserted newlines up
to eight visible lines, then scrolls internally. At high zoom or in a short window,
the visible height can be capped sooner to leave room for other controls. The
short hint reads **Enter to send · Shift+Enter for a new line · / for commands**.
Resizing changes the draft's layout, not its text or the selected conversation.

Open the model button in the composer. Click the model name to search the list,
or use the effort slider if available. Choose **Save** to change the model for all
chats. **Cancel** or Escape leaves the saved choice alone. The header shows the
connection to the local engine and **Usage**. When something needs attention, the
first warning takes the place of **Connected**, with the number of others beside
it. An account with only a weekly allowance has no extra empty quota row. Open the
corresponding header control for a full report. Connected does not mean a request
succeeded.

**OpenAI is busy. Trying again in …** means OpenAI asked Odin to wait, not
that your account's allowance is used up. For a chat, Odin tries another ready
account for that request if possible. Otherwise the countdown shows when Odin
will try again, within the request's time limit (five minutes by default).
There's no need to send the message again. **Stop** cancels the wait.

The conversation **Actions** menu (**⋯**) offers rename, archive, reset context,
pin, folders, delete and notification mute. **Show archived** reveals archived
rows; archiving is not deletion. Read the confirmation before resetting context
or deleting history.
**Thread from here** starts a child conversation with context through that point,
not a continuously updated copy of its parent.

## Sort conversations into folders

Choose the plus button beside **Folders** in the sidebar and name the folder. Drag
a conversation onto it, or choose **⋯ → Move to …**. **Move to Recent** takes it
out again. **New chat here** inside an open folder starts a conversation there.

The folder's own **⋯** changes its color or name. **Ungroup** removes the folder
and keeps its conversations. A closed folder shows how many replies inside are
unread, or a dot while Odin works in one of its conversations.

**⋯ → Pin chat** keeps a conversation at the top, under **Pinned**.

## Attach a file or request knowledge retention

1. Choose **Attach files**, drop a file into the composer, or paste an image.
2. Wait for upload progress to finish. Check the filename and any failure notice.
   Remove a failed or unwanted attachment with its named Remove control.
3. Leave **Add to knowledge** unchecked for ordinary request input. Check it if
   you want that attachment considered for knowledge retention.
4. Send. While another request runs, use **Queue** for attachments, not **Steer**.

**Add to knowledge** selects knowledge-ingestion intent for that attachment during
processing. It is not an automatic knowledge write: the model still needs to use
an available ingestion tool successfully. Inspect the ingestion result and the
source list before relying on retention. To retain document text directly, use
[Settings → Data and privacy → Memory and knowledge → Knowledge](settings.md#state-memory-lists-and-knowledge) and
inspect its result. Settings and the model's knowledge tools share the profile
store; a retained document is not proof every later chat searched it.

The normal upload service allows **10 attachments per turn**, **50 MiB per
attachment**, with prepared upload bytes expiring after **24 hours**. The app
uses the connected core's advertised limits. Upload success does not guarantee
that every MIME type, archive or document can be understood. PDF handling may
need its [first-use download](install.md#choose-a-format).

Removing an attachment before you send discards its upload, and an upload that is
never sent is deleted after 24 hours. A sent attachment, a voice note included, stays
with its conversation until you delete the conversation. Deleting the conversation
deletes its attachments' local copies with it: the uploads, the copies kept to listen
again, its attachment workspace and its saved draft. Deleting a staged
attachment or conversation, or resetting model context, does
not delete a retained knowledge source. Use Knowledge controls for that. Providers
and remote tools may receive file content; attachments are not a local-only promise.

## Send a voice note or audio

With Codex as the provider, Odin hears audio: a voice note you record, or an audio
file you attach (WAV, MP3, M4A and other MP4 audio, WebM, Ogg and Opus, FLAC and
AIFF). A WebM or MP4 counts as audio when it holds only audio. An attached video is
kept so he can listen to its sound when you ask.

1. Choose the microphone button beside **Attach files**. On macOS, the system asks
   once whether Odin may use the microphone.
2. Speak, then choose **Done** to keep the take or **Discard** to drop it. A voice
   note can run up to 19 minutes 40 seconds. Its place in the tray is held from the
   start; when a message already carries the most attachments Odin takes, the
   button says so instead of recording.
3. The voice note appears in the tray with a player; play it back or remove it.
   **Send** waits until it is there.
4. Send. A voice note is the message itself: if it can't be heard and you typed
   nothing, Odin says why instead of answering a message he never got.

If you choose **Done** while Odin reconnects, keep the window open. You can
play the recording in the tray. If the upload failed, choose **Retry voice note
upload** when connected and then **Send**. Retrying the upload doesn't send the message.

The microphone is used only while recording: **Done**, **Discard**, switching
conversations and closing the window all release it. Each audio attachment of a
message you send says how it was heard: **heard**, **heard to** a point (the rest can
follow), **kept to listen to later**, **delivery unknown** (the send's outcome was lost
on the way; it is never sent twice), or **not heard** and why. The labels
show while the app stays open. A request held through a model outage shows them once a resume
settles it. Ask Odin to listen to a file
again, a file on a managed host or a public HTTPS link, and he uses `analyze_audio`.
With a provider that cannot listen, audio is an ordinary file and that tool is not
offered. The copies Odin keeps to listen again are kept for up to 24 hours
(shorter if attachment retention is shorter); the attachment itself stays with its
conversation, as above.

## Play a sound file

Ask Odin for a sound effect, instrumental music or spoken words. OpenAI Sound
can make or extend a clip up to 180 seconds in total. If it isn't available,
check [Images and sound](settings.md#images-and-sound).

Play the WAV right on its file card in chat. Other audio files Odin posts up
to 50 MiB also have a player. If the file won't play here, choose **Open** to
use your usual player or **Save as…** to keep a copy.

## Follow long work with live updates

Turn on **Live updates** in **Settings → General → Conversations**. One switch
covers every conversation, and it starts off. **Show updates while working** lets
notes appear while activity is collapsed. After the task ends, expand activity
to see them again. Turn off this second switch to keep notes inside the list at
all times without changing whether Odin writes them.

While it is on, Odin posts short notes into the conversation as he works: when each stage of the work starts,
before a step that may take more than about 30 seconds, and for a verified finding or a change of plan. A task
usually gets several notes, but not one per tool call. They show as compact lines, not replies, and stay in the
conversation.

- The final reply still comes last and is the only one that notifies you. Notes make no sound or banner and do not
  mark the conversation unread. Search finds them.
- A note written before your newest steer is dropped, and none appears after the final reply.
- Turning the switch off pauses notes at once, also during a running task.

## Steer, queue, stop and resume

While a conversation runs:

- **Steer the current task** sends text guidance to its next safe boundary. The
  message is muted and marked **waiting for Odin to read it** until he has. An
  unsuccessful or uncertain delivery keeps its explanation.
- **Queue a follow-up** submits a later request without rewriting the current one.
- **Stop**, or **Ctrl+.** (**⌘.** on macOS) in Message, asks the current request to stop. Completed
  effects remain completed; stopping does not undo a file write or remote action.

| Receipt or state | What it means |
|---|---|
| **Sending / sent** | Dispatched, or waiting for a receipt. Not proof of admission or completion. |
| **Accepted / confirmed** | The core acknowledged the named operation. Read which operation; this is not a final answer or receiver proof. |
| **Queued** | Accepted for later processing. Steering may not yet have been read; a follow-up may not have started. |
| **Consumed** | The task read steering at its control boundary. Not proof the requested change succeeded. |
| **Unknown / waiting for confirmation** | The outcome is unresolved. It may already have happened; this is not permission to repeat it. |

Controls apply to the request they name, not whichever task starts next. After a
reconnect, let the app reconcile its original receipt. Do not repeat an uncertain
action because no reply arrived. See [Recovery](recovery.md).

An interrupted request may offer **Resume** using preserved input, checkpoints
and remaining budgets. Unknown effects, missing input or incompatible/expired
state can block it. A disabled Resume is not permission to start a fresh copy.
Typing `resume` or `continue` alone does the same for the latest stopped request.
It continues that request as it was, so it takes no attachments: with a voice note
or a file in the tray, the app says so and keeps them. Use **Resume** (or the word
alone), or send them with other words.

If a message's reply is lost (the app reconnects before the core answers), its
attachments stay in the tray, marked as sent and waiting for the answer, and are
not sent again. They go once the core says it accepted the message, and come back,
with your caption, if it refused it; what you have typed or deleted since is kept.
You can still remove them while they wait. While a message is on its way, Send
waits for it, also after you leave the chat and come back, so nothing goes twice.

## Read, copy and save results

- **Copy** on a message offers Markdown or plain text. Code blocks have their own
  copy control. Copying does not rerun the request.
- File cards offer **Open**, **Save as…** and **Show in folder**. Open uses the
  default local application; take care with untrusted files. Save as creates an
  independent copy at the destination you choose.
- Expand the summary before a reply to inspect activity. Consecutive calls of the
  same tool are grouped. Expand a group, then choose a call for its arguments and
  output. If Odin can use more than one computer, each step names the ones it ran
  on. Progress notes and steering messages keep their place. Receipts remain
  inspectable even when a stopped or failed request has no answer. **Load more**
  reads retained evidence, not another execution. Binary evidence is a file, not
  decoded prose.
- **No longer available** means the original bytes cannot be retrieved. Save an
  important available file before expiry; you protect that saved copy yourself.

Tool evidence and file references have separate availability rules. Retained
full tool evidence is kept for up to **24 hours**, has storage limits, and is
checked against current access on each read. Its **Kept until** time is the
latest it stays: when that storage is full, the oldest evidence goes sooner to
make room for new results. Reading does not extend it. A summary can survive
after full evidence is unavailable.

### Stored reports

A report card is a stored result from its original run. **Previous**, **Next**
and **Retry** read its stored pages; they do not rerun the producing check.
**Copy page** copies only the displayed page. Report cards do not offer the file
card's Save as operation. A rendering or access failure is not permission to
repeat its producer.

Report snapshots do not use tool evidence's 24-hour expiry. They are bounded,
access-checked records removed with their conversation; invalidation or changed
access can also make a reference unavailable. There is no promise of permanent
retention or universal 30-day report lifetime. Preserve an important available
page yourself and protect that private copy. A surviving summary is not proof
the underlying report or full evidence is still available.

## Find earlier messages

Choose **Search chats** or press **Ctrl+K** or **Ctrl+Shift+F** (**⌘K** or **⇧⌘F** on
macOS). Choose a folder in the search window to search only its conversations;
choose its name above the results to search all of them again. Open a hit to view
its surrounding history. **Back to latest** returns to current messages. Loading
history and reading retained output are read operations, not a rerun.

Model context can be compacted or reset without deleting the visible transcript.
History retention and evidence availability are separate.

Type `/` for command suggestions. `/status` and `/usage` show reports; `/reload`
reloads context; `/new` and `/search` navigate; `/model` and `/effort` change their
settings; `/stop` and `/steer` affect the selected conversation. Read the
suggestion's stated effect before sending it.
