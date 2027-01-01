# Changelog

## [1.15.0]

**A new look, with themes, folders, a start page and agents you can follow.** Linux, Windows and macOS. Designed and
built by [Uncraftbar](https://github.com/Uncraftbar).

- **New look.** One sidebar holds your chats, folders, Work and Settings. Steps stay folded above the answer, and you
  pick the model at the message box. Odin starts in grey and lilac. To get the colors of 1.14 back, choose
  **Raven Regrets** in Settings → Themes.
- **Themes.** Choose from six light and six dark palettes, or design your own: colors, fonts, text size, spacing and
  reading width, with a preview and a contrast check.
- **Start page.** New replies wait under **While you were away**. With nothing new, the app opens on your latest
  chat. Before, it opened the chat you hadn't used for the longest time.
- **Folders and pins.** Sort chats into colored folders, pin the important ones and search inside one folder. A closed
  folder shows unread replies and running work.
- **Titles.** Odin names a new chat after its first topic, on your computer and without an extra model request.
  Passwords and keys it recognizes stay out of the title. **⋯ → Generate title** names older chats called
  "New chat".
- **Steps.** Steps of the same kind are grouped, and each one says which computer it ran on if Odin can use more than
  one. Open a step for its input and output.
- **Agents.** **Work → Agents** lists agents under the chat that started them. Open one to read its task, steps and
  answer, to steer it or to stop it. An answer Odin sent back for more work is marked.
- **Reading.** Code has line numbers, wrapping and a large view. Tables can be copied, and pictures open in a viewer
  with zoom. **Usage** shows your limits, tokens and context in one place.
- **Faster start.** A profile with a long history could take many seconds to open, or minutes on some PCs. In our
  test with 6,000 stored events the start went from 9.2 to 2.2 seconds.
- **Unsent messages.** A first message you typed in a new chat is still there after a restart.
- **Warnings.** When something needs attention, the top bar says what instead of "Connected". After you acknowledged
  an unfinished clean-up, the model button and other warnings were missing until the next answer. They now stay.
- **Small windows.** The chat list makes room while Work is open. In a narrow window Work covers the chat until you
  close it.
- **Live updates.** The switch is now only in Settings → General, no longer in the top bar.
- **Import from Odin.** It now stands apart from the sign-in buttons and says what it always did: your ChatGPT login
  isn't copied.

## [1.14.1]

**Fewer retries for answers about recent events, and better summaries of long chats with models that think before
they write.** Linux, Windows and macOS (Odin 4.46.3).

- **Correct answers about recent events.** When Odin checks whether the work is finished, the check now gets the date
  in your time zone and knows that tools can return facts newer than the model's training. In our test with GPT-6.3
  Astra it accepted 24 of 24 correct answers (before: 15) and still caught all 21 unfinished ones.
- **Summaries of long chats.** When a chat gets long, or you return to it after a break, Odin summarizes the older
  messages. With a custom endpoint such as OpenRouter, or with Ollama, a model could use up the space for the summary
  just thinking. Odin then kept only short excerpts: 5 of the 26 facts in our test chat instead of 21 or more. Odin
  now adds up to 24,576 tokens for thinking, limited by the output cap and estimated space left in a known context
  window. It never cuts the original text budget. You may wait longer for that reply: 7 to 58 seconds with three of
  our four test models, up to three minutes with gpt-oss-120b set to high thinking.
  Digests and follow-ups after background tasks get the same allowance. ChatGPT logins were not affected.
- **When memory runs out (Linux).** On desktops such as GNOME and KDE, the whole app could close when Linux ended
  one of Odin's commands for lack of memory. If the app's group would stop, Odin now asks the session manager for
  a separate group for the core. Startup waits up to one second, but the move can still happen later. Odin also
  marks commands, background jobs, local MCP servers, skill installs and audio tools to make Linux more likely to
  end those first.
- **Replaced MCP servers.** If you replaced a server with another of the same name while a task was waiting or the
  model was answering, a call could go to the new server. Odin now tells you nothing was sent. This also covers
  switching between a server tool and a skill. Reconnecting, switching a server off and on, or changing its time
  limit doesn't count as a replacement. Scheduled work uses your settings when each run starts. A chat or
  schedule that hands work to a background task keeps the original destination.
- **Lists in `config.yml`.** Switching off a tool could switch another one back on after a restart if you had entered
  it as a variable such as `${OLD_TOOL}`. Editing a list now keeps those references for unchanged entries, including
  MCP server arguments and mail attachment folders. Two arguments with the same text keep their own variables.
  Comments beside YAML anchors stay too.
- **Input for a remote background job (Windows).** Since 1.14.0, sending more than about 5 KiB to a job on a Unix
  host could fail. You can send 8 KiB in one write again. If your computer refuses the command line because it's
  too long, Odin tells you nothing was sent and you can retry with less input.

## [1.14.0]

**Odin makes music, effects and speech, works on Windows PCs over SSH and reads HTML mail.** Linux, Windows and macOS
(Odin 4.42.0 through 4.46.1).

- **Sound.** Ask Odin for instrumental music, ambience, sound effects or speech, up to 180 seconds a clip
  (`generate_audio`, `audio_library`).
  - Play the WAV in chat or choose **Save as…**. The player also appears for other files up to 50 MiB that Odin
    posts as audio, even if the name ends in `.bin` or `.webm`.
  - OpenAI Sound uses your ChatGPT login and the Sound allowance on your plan. There is no extra key to add. With Codex
    on and an account signed in, both tools work whichever model you chat with. Switch either off in Settings → Tools.
  - Describe a voice to find one, or ask Odin to make one. You can hear samples of the ready-made voices. To hear a voice
    you saved, ask for a short line of speech. New voices stay in your ChatGPT account and can't be deleted from Odin.
  - You can continue an earlier clip, including speech in the same voice. The 180 seconds include the original clip.
  - If you edit a WAV in the workspace's `sound` folder, fetching the original saves it under a new name.
    After 30 days Odin removes only unchanged copies from that folder. Your edits and copies in chat stay put.
  - If a download breaks off, ask Odin to fetch the clip again, even after a restart. Once OpenAI accepts an order, Odin
    won't automatically place it again, even if you edit the schedule or restart the app during a retry.
- **Windows PCs as hosts.** In Settings → Hosts, choose **Windows** to add a PC with Windows' own OpenSSH Server.
  Odin runs commands and scripts in Windows PowerShell 5.1, starts background jobs, reads, edits and sends files, and
  checks services and ports. The page shows how to add Odin's key. The connection test tells you whether it found
  Python 3.9 or newer. Without it, only short commands and file reads work. Odin installs nothing on the PC.
- **When OpenAI is busy.** Odin used to treat "too many requests" as a spent allowance and switch to another ChatGPT
  account. Now a chat borrows another ready account for just that request, or waits if none is ready.
  Agents and loops try to wait and use the same account first. The time available for retries is five minutes by default.
  The chat and the agent's card show how long is left to wait. You can stop the wait.
- **Fewer pauses.** Other chats and pages keep working while Odin looks up a web address, webhook or Ollama server,
  installs a skill's packages, writes the audit log or updates the usage summary. The five-minute cleanup finds old
  turns faster, especially in a large history.
- **Mail.**
  - When a message has no readable plain-text version, Odin reads text instead of raw HTML. Table cells stay separate,
    filled-in text fields keep their values and crossed-out prices are marked as such.
  - Search finds words such as "für" and "café". You can open folders with accented letters or an `&` in the name.
    Mail lists mark messages with attachments. Sending over port 465 no longer waits until it times out.
  - In Settings → Tools → Email, choose **Configure** to test the login for reading or sending mail. You can try a
    password before saving it. The test uses the saved server and username and neither reads nor sends mail.
- **Settings and `config.yml`.**
  - A text setting supplied by a variable such as `${TEAM}` keeps values like `#alerts`, `Ops: East`, `0123` and `a\b`
    as text. They could change meaning or stop the app from starting.
  - Editing lists, time limits, hosts and servers keeps the comments around them. New profiles use `search_db_path` for
    the search index folder. A save updates the name already in your file.
  - Saving next to a blank value in `config.yml` could duplicate the next setting and block later edits. That's fixed.
  - Settings → Tools groups tools by what they do. Quick changes save in click order, even if you switch pages.
    Reopening Tools now shows the timeout you just saved. You can change settings while a webhook test is in progress.
- **Schedules, loops and background tasks.**
  - If you change where a running one-time schedule sends its result, it won't run again after it succeeds. A failed
    run can still be retried. Restarting during a retry no longer repeats work that may already have taken effect.
    Reminders and digests can still catch up.
  - New recurring schedules in Settings → Work start with the time zone in Settings → General, or this computer's time
    zone if none is set. The preview shows the offset for each run. The page and `list_schedules` show waiting retries
    and the times of recurring schedules in their own time zones.
  - A cron expression with an end year in the seventh field runs on its last date and then stops. The preview flags
    impossible dates such as 30 February as invalid.
  - Choose **Digest** in Settings → Work for a disk and memory report. Odin now uses the right commands for each host's
    operating system. Background tasks show the current step on their cards.
  - A loop whose runs all failed says why and shows as failed instead of completed. A silent loop no longer announces
    that it is slowing down.
- **Skills and MCP servers.**
  - A skill that opens a SQLite database with plain `sqlite3.connect` while it loads now works right after you save or
    reload it. Until now every call failed until you restarted the app.
  - Quitting just after Odin installs a skill's new packages no longer interrupts the save. If the downloaded
    packages can't replace the ones in use, the installer recommends restarting Odin and trying again.
  - An MCP server Odin starts himself now has 60 seconds instead of 20 to start, allowing time for a first download
    by Docker, `uvx` or `npx`. The page shows the elapsed time. **Cancel** stops the attempt without disabling the server.
- **Hosts and commands.**
  - Login banners no longer spoil file reads, checks or background jobs. On this computer and on Linux and Mac hosts,
    a command that never started can't pass a check that expects a nonzero exit code. This doesn't yet apply to Windows
    hosts. If a remote Linux or Mac host restarts, Work shows why the job failed instead of listing it as running.
  - On Windows, Odin also rates the commands behind `if`, `start` and similar words in `cmd`. On Windows 10,
    `apply_patch` can add or move files into a folder the same patch creates.
- **Images and recordings.** Like Sound, `generate_image` and `analyze_audio` need Codex on and a ChatGPT account
  signed in. `analyze_audio` also needs a Codex chat. Settings → Tools explains what's missing. Once ready, enabled
  tools return on the next message.
  - A voice note you finish while the app reconnects stays in the message box. You can play it there. Once Odin knows
    the upload failed, **Retry voice note upload** lets you try again without recording it again. You choose when to send it.
- **Smaller fixes.** A paused turn on a custom endpoint with reasoning can resume after its context was shortened.
  When a custom endpoint refuses a request partway, the chat says so; some refusals used to look like a finished reply.
  Personal and shared lists can have the same name, and Settings tells them apart. On X11, Odin can switch windows or
  open an app when no window has keyboard focus. If the keyboard library is missing, Settings names the package to
  install.

Upgrade notes:

- Your settings and conversations carry over. With Codex on and a ChatGPT account signed in, the two Sound tools are
  available right after the update.
- `generate_audio` and `audio_library` are now built-in names. If you have a skill with either name, rename it and
  update any workflows that call it. The skill won't load under its old name, even with Sound switched off.
- A host you entered by hand with `os: windows` was treated like Linux until now. It now gets PowerShell.

## [1.13.1]

**Background tasks can use skills and MCP tools with a Codex model, and a setting you change right after switching a tool
is saved at once.** Linux, Windows and macOS.

- **Background tasks (Odin 4.41.1).** With a Codex model, every step of a background task that used a skill or a tool of
  an MCP server failed with "selects unknown tool". These steps now run, and a skill's messages and files reach the
  conversation from there too. Built-in tools, schedules and workflows were not affected. With a Codex model, a task that
  names a tool Odin does not have is now refused before any step runs, also when that step has no input.
- **Saving settings.** After you switched a tool on or off, or saved a time limit, a personality, a preset or a host, an
  ordinary setting changed next was refused once with "Settings changed elsewhere, so they were reloaded", and you had to
  change it again. It is now saved at once. If another window changes the settings in between, an ordinary setting is
  still refused. On the Work page, an outgoing webhook target you have just added can be tested, edited and deleted
  without refreshing the list first.
- **Screen readers.** The Live updates switch at the top of a chat said "not changed" even when it was unknown whether
  the change had been saved. It now says so. The switch in Settings → General is now read out with its explanation.
- Odin 4.41.1's other two fixes, port checks of a host that never answers and changing a webhook's events, were already
  in 1.13.0.

## [1.13.0]

**Computer use that finishes everyday tasks, and the fixes of Odin 4.37.0 to 4.41.0.** Linux, Windows and macOS
(Odin 4.36.0 through 4.41.0). Computer use itself is still Linux with X11 only.

- **Computer use, rebuilt (Linux, X11).** Odin's own test of twelve everyday tasks (Krita, LibreOffice, Firefox,
  Inkscape, file manager and dialogs) went from seven finished to all twelve with these changes:
  - He sees more: screenshots keep small text and thin lines readable, he can look at part of the screen at full
    resolution, and he gets a list of the windows he may use.
  - He can switch to a window that is already open, and open an installed app when a task needs it. **Apps Odin may
    open** in Settings → Tools limits that to the apps you list, or turns it off. An app he opened stays open when
    Odin exits.
  - Apps with a dash, "…" or other special character in the window title (LibreOffice, Firefox, "Save As…" dialogs)
    are no longer out of reach. A window's own close, minimize and maximize buttons can be clicked.
  - Closing a window, confirming a dialog, dragging and open submenus are recognized as done instead of reported as
    failed. Slow repaints are waited for, and a batch of steps stops less often because of its own redraws. When one
    does stop, the report names the step and what to do next.
  - The `.deb` now recommends `libxkbcommon-x11-0`. On a desktop without that library, Odin could click but not type.
- **Saving settings.**
  - A save is checked the way the next start will read the file. If it would stop the app from starting, or change
    another setting, it is refused with the reason and nothing is written.
  - A `${VAR}` reference in the configuration file stays there through later edits, also in lists, webhooks and MCP
    servers and in their addresses. An address you enter with a sign-in or a key is kept as you typed it. A refused
    save does not show a variable's value.
  - Saving or deleting a webhook changes only that webhook in the file, and your comments around it stay. Before,
    another webhook written there by hand could be overwritten or dropped.
  - A webhook without a name shows its address without the sign-in and without what follows a `?` or `#`, where a token
    can be. Before, both could show there, and the password could end up in the configuration file. Give such a webhook
    a new name. A webhook without a name can also be changed when its address is longer than 128 characters.
  - Changing the agent model no longer applies another model's thinking mode. Switching a custom endpoint's preset or
    address is checked together with the rest of the settings.
- **Skills.**
  - The Skills page opens while Odin is still installing a skill's packages. Saving or deleting that skill from the
    page is refused until he is done, and changes nothing. New code replaces the skill's file only after it has
    loaded.
  - Files and messages from a skill reach the conversation at once from loops, schedules and agents. Background tasks
    no longer drop them when Odin uses Ollama or a custom endpoint. With a Codex model, a background task still can't
    run a skill ([#187](https://github.com/Calmingstorm/Odin-Desktop/issues/187)); that was already so in 1.12.1.
  - `http_get` and `http_post` return audio, PDFs, archives and Office documents as `bytes`, ready for `post_file`,
    instead of as damaged text.
- **Reminders and schedules.**
  - "Friday evening at 9:00" is 21:00, not 9:00. "Friday evening" and "friday after 5pm" are refused with an example;
    they silently became 9:00 in the morning. Offsets such as `UTC-5` and `+05:30` are understood, and a time zone
    name Odin does not know is refused instead of ignored.
  - Creating or changing a schedule answers with its next run. `list_schedules` shows the zone each cron schedule
    runs in.
  - Every new run has all of its retries. A step reads the complete result of the step before it, not a shortened
    preview. Resetting failures no longer runs a finished one-time schedule again.
- **Failures count as failures.** A refused or failed `web_search`, a failed browser action, skill change, list change
  or knowledge import is now recorded as failed, where it used to look like a success. A `validate_action` check that
  never ran, or whose connection was lost, reports `error`. It never passes, and is not called a failed check.
- **Web pages, files and attachments.**
  - With `links: true`, `fetch_url` and `browser_read_page` also list the page's links. `fetch_url` says what a file is
    and which tool reads it, reads pages in older encodings, keeps table cells apart, and says when a page has no
    readable text.
  - Text files in UTF-16, UTF-32 and Windows-1252 are readable, and a TypeScript file is no longer taken for a video.
    An image over 5 MiB or a PDF over 25 MiB is saved for the file tools instead of dropped.
  - `analyze_pdf` reads page lists such as `1,3,5` and open ranges such as `4-`, and says when a page does not exist.
- **Hosts and commands.**
  - A host with a login banner passes the connection test, and `apply_patch` and raw reads work on it. A changed host
    key is recognized, and a failed test says why.
  - A local command that asks a question gets end-of-file instead of waiting. `run_script` keeps the script's
    extension, so Node runs `import` and top-level `await` (name it `.mjs` where Node needs that).
  - A finished job's run time stops counting, a mistyped poll cursor is called that, and a loop that keeps polling a
    stuck remote job is noticed, as it already was for local jobs.
- **Models and MCP.**
  - A long turn that had to shorten `search_history` or `search_knowledge` results no longer ends with an error.
  - A model's content refusal ends the turn with the refusal at once, and an answer a content filter cut off is shown
    as incomplete. A tool-call stream that contradicts itself runs nothing and is asked for again.
  - MCP servers that answer the first request with an error of their own, such as mcp-go and the Rust SDK, connect.
    A result sent both as text and as data is shown once.
- **Smaller fixes.** `manage_list` prefers an exact item name and asks when a partial one fits several items. A
  message to an agent that has ended says that it was not delivered, and what to do instead. A mail folder the server
  refuses is named. `search_history` and the recent actions show UTC, and say so. `search_audit` lists schedule events
  apart from tool calls. Editing or deleting a learned entry changes the one you chose, also when two share a key. A
  loop that ends because the model refuses its goal says so in the conversation.

Upgrade notes:

- No settings change is needed; your settings and conversations carry over.
- **Background tasks and workflows:** a step that fails in one of the ways above now stops the run, unless the step
  says `on_failure: continue`. The schedule runs again at its next regular time.
- **Your own skills:** check a skill that downloads a file and then treats it as text; it gets `bytes` now.
- **Computer use:** with it on, Odin may open any installed app. To prevent that, empty **Apps Odin may open** and
  restart Odin.
- Not part of this release: Odin's auto-steer, because a message you send while Odin works already joins the running
  turn here, and his Update button. **Check for updates** still opens the release page.

## [1.12.1]

**Live updates post notes more often.** Linux, Windows and macOS (Odin 4.35.3).

- With live updates on, Odin now adds a note when he starts each stage of the work (for example gathering
  information, making changes, checking results) and before a step that may take more than about 30 seconds, as well
  as for a verified finding or a change of plan. Several notes per task are normal; he still does not add one to every
  tool call, and he still respects a request for silence. Before, he noted only long steps, findings and changes of
  plan and skipped routine steps, so a long task could show a single note.
- Nothing changes while live updates are off.

## [1.12.0]

**Live updates: short progress notes in the conversation while Odin works.** Linux, Windows and macOS (Odin 4.35.0
through 4.35.2).

- **Live updates (optional, off by default).** Turn on "Live updates" in the chat page's top bar, beside the model
  switcher, or in Settings → General; one switch covers every conversation. While it is on, Odin posts short
  one-line notes into the conversation beside his tool calls: a long step, a verified finding, a change of plan.
  They appear as he works, as compact lines rather than reply bubbles, and stay in the conversation afterwards.
  - Odin marks each note with `Update: ` so other text beside a tool call is never posted; the note shows without
    that label, as a plain sentence. His replies are shown as written, even one that starts with `Update:`.
  - The final reply still arrives last and still notifies you. Notes make no sound or banner and never mark a
    conversation unread. Search finds them like any other message.
  - A note goes out once, when the first tool of its batch really starts. A note written before your newest steer,
    or still waiting when the turn ends, is dropped, so none appears after the final reply. Steering works as before.
  - Turning the switch off pauses notes at once, also mid-turn. A turn resumed after an outage follows the switch as
    it is when the turn resumes.
  - With live updates off, Odin behaves exactly as in 1.11.0: his requests, replies and conversations are unchanged.
- **Agent and loop receipts mark a cut goal** (Odin 4.35.1). The receipts from `spawn_agent` and `start_loop`
  preview the first 100 characters of the goal. A longer goal used to stop mid-word; it now ends with "…" at a
  word boundary when one is near. The agent or loop still receives the whole goal.

Upgrade note: no change is needed. Live updates start off; your settings and conversations carry over.

## [1.11.0]

**Odin listens: voice notes, audio files and recordings, and a record button.** Linux, Windows and macOS
(Odin 4.31.0 through 4.34.0).

- **Audio input, on all three platforms.** With Codex as the provider, Odin hears the audio files you attach (WAV,
  MP3, M4A and other MP4 audio, WebM, Ogg and Opus, FLAC and AIFF). A WebM or MP4 counts as audio when its streams
  are audio only; an attached video is kept so he can listen to its sound when asked. With the new `analyze_audio` tool he can listen again later, with an optional question and time
  range, to a recording you attached, a file on a managed host or a public HTTPS link. `gpt-6.3-astra` hears audio
  directly; another Codex model gets notes from a separate `gpt-6.3-astra` listening request and keeps its place.
  Each audio attachment says how it was heard, while the app stays open: heard, heard to a point (the rest can
  follow), kept to listen to later, delivery unknown (a send whose outcome was lost; it is never sent twice), or not
  heard and why. A request held through a model outage shows it once a resume settles it. With a provider that cannot listen, audio goes as an ordinary file, as before, and
  `analyze_audio` is not offered.
- **A record button.** The microphone button beside Attach records one voice note at a time, up to 19 minutes 40
  seconds. The take goes to the tray of the conversation it started in, where you can play it back or remove it
  before sending. Its place in the tray is held from the start, so a long take is never lost to a full message, and
  Send waits until the take is in the tray. A voice note is the message, as a voice message is on Discord: if it can't be heard and you typed
  nothing, Odin says why instead of answering a message he never got. The microphone is on only while recording:
  Done, Discard, switching conversations and closing the window all release it, and the app still refuses the
  camera, the screen and every other permission. On macOS, the system asks once whether Odin may use the microphone.
- **The audio worker is isolated on every platform.** FFmpeg reads untrusted media, so each run is fenced in:
  - Linux, as in Odin: the system's FFmpeg 6.1 or newer under bubblewrap and prlimit. The deb recommends `ffmpeg`,
    `bubblewrap` and `util-linux`; without them audio input stays off and Odin's log names the
    missing piece.
  - macOS: Desktop's own FFmpeg 7.1.6 build, under a deny-by-default sandbox profile (no network, no files but its
    input and output, no other programs), with CPU-time, file-size and memory limits and its own deadline. macOS
    cannot cap address space this small, so the worker's memory footprint is checked every 2 ms and its peak again at
    the end: a run that passes 768 MiB is stopped and refused. A run can pass the limit briefly before a check sees
    it (about 50 MiB in tests); a footprint that can't be read stops the run as a setup failure.
  - Windows: the same FFmpeg build, each run in a new, less-privileged AppContainer of its own (deleted afterwards),
    in a Job that caps committed memory at 768 MiB, CPU time and processes and ends the run if Odin exits, with
    Win32k and other mitigations on. Windows has no per-file size limit, so the Job's writes are checked about every
    millisecond and each output's size again at the end: a run past its output limit is stopped and refused. A run
    can write a little past it before a check sees it; writes that can't be counted stop the run as a setup failure.
  - The FFmpeg build is minimal (LGPL; audio decoders only; it reads and writes only through pipes, with no network)
    and is built from the pinned, signature-checked FFmpeg 7.1.6 release. Its exact source, recipe and build records
    are attached to this release.
- **GPT-6.3 Astra leads every Codex model list** (Odin 4.31.0): the main chat, agent and background-work pickers,
  and the candidates automatic agent selection uses when you haven't chosen any. A list of models you chose is not
  changed, and new profiles keep their defaults.
- **MCP tool limits go higher** (Odin 4.34.0): up to 256 tools from one server and 512 in total (Settings → MCP; the
  defaults stay 40 and 40). A server may list up to 256 tools. Codex replies that repeat a large tool catalog are read
  in full, up to 8 MiB per line.
- **Fixes from Odin 4.31.0 to 4.33.0:**
  - When a model request fails, Odin says so in the first person and names no model, provider or error; the detail
    stays in the log. A request the model refuses is never resent, and an agent tells its parent a short reason.
  - A reply the model cut short ends with "[This response was cut off before it finished.]".
  - The history note for a turn kept through a model outage follows your resume settings, and an automatically
    resumed answer that used tools is stored whole.
  - Command and tool results keep their first line's indentation, and reading a running job's long unbroken output
    no longer freezes Odin.
  - A one-time schedule that fails with an exception carrying no message keeps its retry, and the scheduled
    infrastructure digest uses macOS commands on macOS hosts.
  - Audit search finds accented and non-Latin keywords; an MCP result's resource link keeps its address and name, and
    a text with a broken emoji half no longer fails the call.
  - A knowledge document re-saved with only a letter-case correction replaces the old one.
  - Settings values such as `on` or `1:30` are saved so they read back as written, and a save that would not read
    back the same is refused, so a save can't leave Odin unable to start.
  - Fetching a URL also refuses multicast and reserved addresses.
- **Fixes in Desktop:**
  - Stop reaches a request from the moment it starts, also while its attachments are being prepared: stopped before
    its turn starts, it sends nothing to the model (not even a history summary). It used to answer that the request
    wasn't running, and the request went on. A stopped request is recorded as stopped even with turn durability off.
    A request stopped while it keeps an audio or video copy waits for that copy to be written, so deleting the
    conversation afterwards deletes it too.
  - Removing an attachment before sending discards its upload, and an upload that is never sent (left when the app
    closed, say) is deleted after 24 hours. Both used to stay in the profile.
  - Deleting a conversation deletes its attachments' local copies (the copies kept to listen again and its attachment
    workspace) and its saved draft, as well as its uploads.
  - `continue` or `resume` alone with attachments in the tray no longer resumes stopped work and drops them: it is
    refused with the way out (Resume, or other words), and the attachments stay. The refusal stays that message's
    answer if it is sent again.
  - A message whose reply was lost keeps its attachments in the tray, marked as sent and waiting, until the answer
    arrives: they go once it is accepted, and come back with the caption if it is refused (unless you typed or
    deleted something since). They are never sent twice, and you can still remove them. While a message is on its
    way, Send waits for it, also after you leave the chat and come back.

## [1.10.0]

**Computer use keeps its place between replies, and GPT-6.2 is here.** Linux, Windows and macOS (Odin 4.27.0
through 4.30.0).

- **Computer use pauses at the end of a reply instead of closing (Linux, X11).** Odin lets go of the mouse and
  keyboard but keeps the task. Your next message that needs the screen resumes it with a fresh view, and Odin never
  repeats an action from the earlier reply. A reply you stop, or one that fails, still closes the task. Also from Odin
  4.27.0 to 4.27.4:
  - When you move the mouse or another window takes focus, Odin brings back the exact window it was using without
    clicking, including a dialog of the same app.
  - If you press a key just as Odin is about to act, it waits and tries once more.
  - Batches are larger: up to 16 actions, 512 stroke points and 1,024 typed characters. Batches also run on
    Desktop now: before 1.10.0 every batch was refused before its first action, so Odin fell back to one action
    at a time.
  - Painting over earlier strokes no longer stops a batch, long text goes into a field in one action, and a webcam or
    keyboard that reconnects no longer ends a stroke.
  - A window that another app opens and closes somewhere on the desktop no longer voids Odin's next action.
  - A task can run for 4 hours, closing after 30 idle minutes, with up to 2,000 actions (it was 20 minutes and 200).
  - **Check recovery** in Settings → Tools can close a stuck task while its controller is still running, once Odin
    proves that its own virtual input devices have every key and button up. Settings shows that as "Cleanup proof".
    It does not cover your physical keyboard and mouse.
  - The computer-use tool descriptions are about three quarters shorter.
- **GPT-6.2 Astra and Sol lead every Codex model list.** `gpt-6.2-astra` is first and `gpt-6.2-sol` second for the
  main chat, agents, background work and automatic agent selection. Both accept efforts `low` through `max` (not
  `none`), with usable input budgets of 921,597 tokens. New profiles keep their defaults, and a list of models you
  chose is not changed.
- **Fixes from Odin 4.27.6, 4.29.0 and 4.30.0:**
  - A long answer from a reply that used many tools is remembered whole. It was cut to its last paragraph, so a
    follow-up lost what it said. The newest 20 messages (it was 12) always skip the keyword filter.
  - Checking a running job whose output keeps growing no longer draws a false "no new output" warning that could stop
    the reply.
  - `post_file` reads a local file off the main loop, at most 25 MB plus one byte. A named pipe or a device is refused,
    and a file that is too large reports its real size.
  - A web page that fails to load says why (name not resolved, timed out, connection failed) instead of "blocked by
    client". `fetch_url` says "timed out (15-second per-request limit)" and answers HTTP 403 with a fixed explanation,
    and `web_search` decodes HTML entities once.
  - A `${VAR}` placeholder inside a comment in the configuration no longer stops Odin from starting.

## [1.9.0]

**Odin can act on the first agent that finishes.** Linux, Windows and macOS (Odin 4.26.0).

- **`wait_for_agents` can return when the first agent finishes.** The new optional `return_when: "any"` returns the
  whole roster as soon as any listed agent has finished, so Odin can act on the first result while the others keep
  running. An agent that finished earlier counts, including one whose result is only on disk now, so the description
  tells the model to leave out the IDs it has already handled. Nothing is cancelled, and a message to a waiting agent
  still interrupts the wait first, as does stopping it. Without `return_when` (or with `"all"`), the wait is as
  before.
- **Agent results arrive fuller.** Each agent's preview in a wait now uses as much of the existing tool-output budget as
  the roster leaves, up to 8,000 bytes per agent, instead of stopping at 800. A result that fits arrives whole, without
  a follow-up `get_agent_results` call; longer results still page with `get_agent_results`. A wait's result is
  therefore larger than before, within the same budget.

## [1.8.0]

**A new Codex model: `gpt-6.1-terra`.** Linux, Windows and macOS (Odin 4.25.0).

- **`gpt-6.1-terra` is a supported Codex model.** It is capable, slightly less capable than `gpt-6.1-sol`, and
  cheaper. It sits between `gpt-6.1-sol` and `gpt-6-sol` in every model list: the main chat model, the agent model,
  the background-work model, and "Models Odin can choose from" for automatic agent selection.
  - It accepts all six reasoning efforts, `none` through `max`. (`gpt-6.1-sol` does not accept `none`.)
  - Its usable input budget is 921,847 tokens (measured 2026-10-26), the same class as `gpt-6.1-sol`.
  - Automatic agent selection describes it as "capable model, slightly less capable than gpt-6.1-sol but cheaper;
    use for cost-sensitive coding and agentic work, escalating to gpt-6.1-sol for harder problems". Your description
    of it replaces that text, as for every model.
- **Automatic agent selection with no models chosen can now pick `gpt-6.1-terra`.** A list of models you chose is
  not changed: add `gpt-6.1-terra` to it to let agents use it. New profiles keep their defaults: main chat and
  background work on `gpt-6.1-sol`, agents chosen automatically.

## [1.7.0]

**Odin can post a file a tool returned.** Linux, Windows and macOS (Odin 4.24.0).

- **`post_file` posts a tool's file.** A file an MCP server returns, such as a photo from a phone MCP server, is kept
  with the tool's result. You could open it from the tool's details, but Odin could not post it into the conversation.
  `post_file` now takes that file's cursor from the result's attachment list (`attachment`), in place of a host and
  path, and posts the exact bytes as a conversation file named from the file (`retained-….jpg`).
  - It needs the same permission as reading the tool's output, plus `post_file`. A file from another conversation, or
    one whose stored bytes no longer match their checksum, is refused, and nothing is posted.
  - The posted copy belongs to the conversation like any posted file, so it stays after the tool's own output
    expires (24 hours).
  - Posting a host file is unchanged.
- Odin 4.24.1 fixed scrolling on Odin's web Chat page. Odin Desktop's chat already stays at the bottom while images
  load.

## [1.6.1]

**A managed host that stops answering ends its calls in about a minute.** Linux, Windows and macOS (Odin 4.23.0).

- **SSH sends keep-alives.** A host that went to sleep or dropped off the network in the middle of a command held the
  call until its tool timeout (15 minutes for a command, 5 for a file read or a patch), and a reused connection to it
  held the next call too. SSH now checks the connection every 15 seconds and gives up after three checks go
  unanswered, about 45 to 60 seconds of silence. A host that is still there answers the checks, so long quiet commands
  keep their connection. A call ended this way says its outcome is unknown, as a timed-out call did, and is never sent
  again; a call through a reused connection also says the connection was lost. The next call opens a new connection,
  which fails within its 10-second connect limit while the host is still away. On Windows, Odin Desktop's own SSH
  runner and file reader send the same keep-alives.
- Odin 4.23.0's other fixes concern parts Odin Desktop does not have (Codex account files, which Desktop keeps in
  the keyring; the web Chat page), or came in 1.6.0 (the `run_script` branch check).

## [1.6.0]

**Scheduled work starts on time, and a failed keyring save no longer loses a Codex sign-in.** Linux, Windows and
macOS (Odin 4.22.0).

- **Schedules no longer wait for each other's slow actions.** Due schedules run in lanes by kind: reminders,
  webhooks, and everything else (checks, workflows and digests). A lane runs one schedule at a time, as the
  scheduler ran all of them before, and never waits for another lane, so a reminder or a webhook starts on time
  beside a long check. A schedule that waits for its lane, or for its own long run, starts as soon as it can and
  is not counted as missed. Desktop's missed-run rule is unchanged for time the app wasn't running or was asleep:
  such an action still waits for you to run it, and a missed reminder still arrives once with its notice.
- **Webhook schedules never reach a cloud-metadata address.** Saving one that targets `169.254.169.254` or another
  metadata address is refused with that reason, a saved one is refused when it runs, and a redirect to one is
  refused. Private and homelab addresses still work.
- **A Codex sign-in survives a keyring that fails while a token refreshes.** Refreshing a Codex token uses up the
  old one. If the keyring then failed to save the new one, or could not even be read to check the account (locked
  or unavailable), the account was lost and needed signing in again. The new token is now kept and saved to the
  keyring at the next request, also after the account list reloads, and it is never written to a file. A token the
  keyring could not check is used only once the keyring answers again; until then, requests on that account say
  the keyring is unavailable instead of offering the spent token again.
- **A failed test's "stale branch" note checks the right repository.** It looked at the folder Odin Desktop runs
  from and compared with `origin/<branch>`. It now asks git in the folder the test ran in (its leading `cd`, or the
  workspace) and compares with the branch's own upstream, within one time limit. A branch without an upstream is
  reported as such, never as up to date.
- **A tool call that fails no longer leaves its sibling calls running unseen.** When one call of a batch fails the
  turn, every other call of that batch now finishes first, so the turn's Stop and its records still cover them.
- **Stop and Steer still reach a running chat after its session is pruned or reset.** Housekeeping used to drop the
  running request's stop and steer ownership once the conversation's session went away, for example when other
  conversations' replies pruned idle sessions during a long turn.
- **A request's attached files stay until its turn ends,** including a resumed turn, even when cleanup runs with a
  short retention.
- **Housekeeping also runs while the app is quiet.** Old attachment files, finished turn records and stuck-agent
  checks were cleaned only after a reply. A timer now checks the same throttled pass.
- **Smaller fixes, as in Odin:**
  - `apply_patch`: editing a file that has another hard link keeps the other link's permissions (on Windows, its
    access list).
  - Email: a message with an unknown charset label is read as UTF-8 instead of failing.
  - `analyze_pdf`: a scanned, image-only PDF (or page selection) gets the "no extractable text" advice.
  - Knowledge: a document that shares only one repeated boilerplate chunk with another is no longer refused as a
    near duplicate.
  - Archive search reads the newest archives first.
  - Skills: saving code that doesn't load over a skill that failed to load keeps the original file and its error;
    before, the file was deleted while the message said the previous version was kept. A file that holds another
    loaded skill is never overwritten.
  - `read_conversation`, `search_history`, `search_knowledge` and `search_audit` treat an empty or null number as
    not given, and say "must be a whole number" for anything else.

Odin 4.22.0's web chat, Discord, WebUI, packaging and channel-log changes don't apply to Desktop. The stale-branch
check reads the whole command or script for its leading `cd`, by POSIX rules. On Windows that means a single-quoted
folder (`cd 'C:\work\app'; pytest`) or one written with forward slashes (`cd "C:/work/app"; pytest`). A
double-quoted folder with backslashes, PowerShell's `Set-Location` and cmd's `cd /d` are not read, and the check
then looks in the workspace instead.

## [1.5.0]

**A remote command stops when its call does, and a silent loop's quiet check is no longer an error.** Linux,
Windows and macOS (Odin 4.21.1).

- **A remote command stops with the call that ran it.** On a remote host, `run_command`, `run_script`,
  `run_command_multi` and `validate_action` checks now run under a small Python helper on the host that owns the
  command's processes. When the call is cancelled (stopping an agent from its Work card or with `kill_agent`),
  times out, or Odin Desktop quits, the command gets TERM, then KILL 3 seconds later. Before, only the ssh client
  on this computer stopped, and the command kept running on the host. Stopping a chat still lets a command that is
  already running finish or reach its time limit, as before.
  - Work a command starts in the background with its output sent elsewhere (`nohup job >/dev/null 2>&1 &`) keeps
    running, as before.
  - The host needs `python3` (on a Mac, the developer tools). Without it, the command runs as before, after a
    one-line notice in its output.
  - Output and exit codes are unchanged, except that a command killed by a signal now reports 128 plus the signal
    number, as a shell does (ssh reported 255).
  - The host's login shell reads its startup files once more per command.
- **A remote command that may have started is never sent twice.** A timeout or a lost connection (exit status
  255) used to send the same command again. It is now reported once and marked as an uncertain outcome, because
  the command may have run. On Linux and macOS, a shared connection that never reached the host is still retried,
  since nothing was sent. On Windows, which has no shared connections, such a command gets one attempt.
- **Windows: a command too long for Windows is refused before anything is sent.** Windows limits a program's
  command line to 32,767 characters, and the helper adds about 6,000. Quotes, backslashes, characters outside the
  Basic Multilingual Plane and scripts (sent base64-encoded) take more room than their length. The error gives the
  length and Windows' limit, and says that nothing was sent. Keep a remote command or script well under about
  19,000 characters, or put it in a file on the host.
- **Windows: if Windows doesn't confirm that the ssh client exited, the result says so.** The outcome is then
  marked uncertain, because the remote command may still be running.
- **A silent loop's quiet check is its answer.** A silent loop replies with nothing when there's nothing to report.
  Every provider treated that as a failed request: the Codex client sent it twice more and counted a failure. A
  reply that finished normally with no text is now the check's answer on its first request. A refusal, a cut-off
  or unfinished reply, or a malformed one is never taken as one, including an OpenAI-compatible or Ollama reply
  whose `tool_calls` field is malformed (`{}`, `false`, `0` or `""`). Chat, agents and other loops keep the old
  handling.
- **Ollama: a reply with null content no longer fails with a Python error.** It counts as a reply without text: a
  silent loop takes it as a quiet answer, and everything else gets the usual empty-reply handling.

Limits, as in Odin: processes that leave the command's process group or session, a helper killed with
SIGKILL, or a host failure are outside this cleanup. During a network outage it waits until the host notices the
closed connection. Odin's `read_channel` change doesn't apply: Desktop reads a conversation with
`read_conversation`.

## [1.4.1]

**Reading a folder on Windows, and stopping work that has already ended, now give Odin's own answers.** Linux,
Windows and macOS.

- **Windows: `read_file` on a folder says it is a directory.** Reads on the Windows computer itself don't go
  through a shell, and Windows can't open a folder, so reading one said "Permission denied" and Odin was offered
  `sudo`. It now says `Error: <path> is a directory, not a file.`, as on Linux and macOS, for a folder or a link to
  one. A file that really can't be opened still says "Permission denied".
- **Stopping or messaging work that has ended gets Odin's own answer.** `kill_agent`, `send_to_agent`,
  `cancel_task`, `stop_loop` and `manage_process` kill said only "bound work control is not available" when the
  agent, task, loop or process had ended or didn't exist. They now answer as Odin does:
  - `kill_agent` on a finished agent: "Agent '…' already in terminal state: completed. Kill signal sent to 0
    descendant(s)." This isn't an error.
  - An unknown ID: "Agent '…' not found.", "No task found with ID …", "No loop found with ID …" or "No process with
    PID …".
  - Something that has ended: "… is not running (status: …)" or "Process … already completed.".
  - `manage_process` kill reports these as failures, as Odin does. Before, they counted as successes.
- **Killing a finished agent still stops the agents it started that are running**, as Odin's `kill_agent` does.
  Once a finished agent had been cleared (five minutes after it ended), a kill no longer reached its sub-agents
  that were still running, or their background jobs. Each one is now stopped through its own Work card, which
  records the stop.
- Outbound webhooks no longer get a `loop.stopped` event when `stop_loop` stopped nothing.

## [1.4.0]

**Stopping an agent stops the background jobs it started, and a start on an unreachable host fails fast.** Linux,
Windows and macOS (Odin 4.20.0).

- **Cancelling an agent stops its background jobs.** Cancelling an agent from its Work card, or with Odin's
  `kill_agent`, now also stops the background processes that agent (and the agents it started) launched with
  `manage_process`, including one still starting. The cancel's receipt lists each job and how it ended.
  - When a stop can't be confirmed, the receipt says so (`outcome_unknown=true`), Odin keeps ownership of the job,
    and a shutdown or host revoke doesn't claim its cleanup is complete.
  - On macOS a stopped job is reported as a best-effort stop of its session, as macOS jobs already were.
  - The card stays "requested" until the jobs' cleanup has finished, never "done" before it.
  - Unchanged on purpose: an agent that finishes, fails or times out leaves its jobs running.
- **A remote background job makes one direct connection attempt.** When the host can't be reached, Odin says that
  nothing was started and retrying is safe, in seconds instead of after several retries. A failure that leaves the
  outcome uncertain is still reported as unknown and cleaned up as before. Other remote commands keep their retries.
- **`search_audit` returns one result per tool call**, showing approval and outcome separately (succeeded, failed,
  denied, cancelled, outcome_unknown, started), and its status filter matches those outcomes. Settings → Records
  still lists the raw audit records.
- **Search:** knowledge results say how they matched (similarity, keyword match), and exact ties put keyword hits
  first; history search keeps to its limit and refuses a blank query.
- **`read_file`** refuses a directory in both modes, raw reads work on hosts whose login shell is zsh (macOS), and
  numbered reads of non-UTF-8 files no longer start with gawk's locale warning. Windows reads of remote hosts get
  the same fixes.
- **`apply_patch`** ends lines added to an empty file with a newline, and gives an unterminated last line a line
  break when lines are added after it. Every other line ending is kept byte for byte.
- **Schedules:** a fixed-time schedule fires once, not twice, on the night clocks fall back.
- **Process output:** a poll offers more output only when some was actually held back.

## [1.3.3]

**A command that finished while Odin was busy keeps its real result.** Linux and macOS (Odin 4.19.2).

- **A finished local command no longer comes back as "Local command supervisor ownership lost".** Every local
  command runs under a small helper that confirms the command and everything it started have exited, reports that,
  then waits up to two seconds for Odin's acknowledgement. When Odin was busy for longer than that, the
  acknowledgement came too late, and the finished command was reported as a failure with an uncertain outcome,
  although its output and exit code had arrived. `run_command`, `read_file`, `run_script` and the other foreground
  local commands now return the real output and exit code in that case.
  - Unchanged on purpose: the command's cleanup is still recorded as unconfirmed, and every other failure (a
    timeout, a helper error, cancellation) is reported as before. Background processes (`manage_process`) behave as
    before.
  - The engine log's warning now names the failing stage, for example
    `Local supervisor settlement failed at ack (ConnectionResetError)`.
- Windows didn't have this problem: commands there run in a Windows job object, without this helper.

## [1.3.2]

**New large results keep their full output when storage is full, and an ambiguous patch says where it matched.**
Linux, Windows and macOS (Odin 4.19.1).

- **A full tool-output store makes room instead of refusing.** Odin keeps a full copy of each large tool result for
  up to 24 hours, so he can read past the start and end he sees first. The store holds 64 MiB. Before, once it was
  full, every new large result lost its middle for good while older results waited out their 24 hours. Now the
  oldest results expire early, oldest first, and only as far as the new one needs.
  - A tool output's **Kept until** time is now the latest it stays: it can go sooner when newer output needs the
    room, and reading it then says it is no longer available.
  - A result's files leave together with their manifest, and are held while their result is delivered, so the
    result's file reference is readable when the reply arrives.
- **`apply_patch` says where an ambiguous change matched.** When the unchanged lines around an edit appear in more
  than one place, the patch is still refused and nothing is written, but the error now names up to five matching
  lines, each with the line above it, and advice that fits the case, so Odin can fix the patch in one more try.

## [1.3.1]

**Exit ends cleanly on a slow, busy machine, so the next install doesn't ask for a restart.** Linux, Windows and macOS.

- **A slow shutdown is no longer recorded as unknown cleanup.** Right after Odin starts, or while an installer runs,
  a busy machine can keep Odin's core from answering for a few seconds. Exit gave the core 5 seconds in all to accept
  the shutdown, counting the answers to requests it was still working through, then recorded the cleanup as unknown
  even though the core went on to shut down in order. On Windows the next install or uninstall then refused until
  the computer restarted.
  - Exit now first lets the core answer what it was already asked, for as long as answers keep coming, then gives the
    shutdown request 10 seconds of its own. An acceptance that arrives while the core is being stopped still counts.
  - A core that answers nothing is stopped as before. A request that reaches its own deadline without an answer
    counts as no answer, so Exit doesn't wait on behind it. A frozen core takes at most about 5 seconds longer to
    stop.
- **The tool reference links `report_to_parent` to its source.** Its link pointed at an Odin revision older than the
  file and returned a 404; it now points at the revision Desktop carried it from.

## [1.3.0]

**Spawned agents can report back while they work.** Linux, Windows and macOS.

- **Interim reports from agents.** A new agent-only tool, `report_to_parent`, lets a spawned agent queue a report for
  whoever spawned it: its parent agent, or the conversation that started it. The agent gets a receipt at once and
  keeps working; the receipt confirms queuing, not reading. A report never wakes a wait or interrupts work. It is
  delivered at the recipient's next eligible step, in one message marked as agent-produced evidence, not
  instructions, and the recipient can answer with `send_to_agent`. Final results stay the complete record (Odin
  4.19).
  - Only spawned agents get the tool; conversations, loops, schedules and skills never do. It is listed in Settings →
    Tools → Built-in tools, so you can switch it off there.
  - Empty reports and reports over 12,000 characters are refused, and so are reports that would put the reports
    waiting for the recipient over 60,000 characters, reports from an agent that a schedule or loop started (there is
    no conversation to report to) and reports to a recipient that is stopping or closed. Refusals say why; reports
    are never truncated.
  - Waiting reports are held in memory and discarded unread when the recipient finishes, stops or is replaced, or the
    app quits. The sending agent's audit log and history keep the report text either way.
- **Agents are told which tool reports back.** `spawn_agent` now tells the model, when it wants interim reports, to
  brief agents with their agent-only `report_to_parent` tool rather than `send_to_agent`, and `send_to_agent` says
  the same. A live test showed a spawner briefing agents to report with `send_to_agent` (Odin 4.19).
- **Calls an agent holds back say why.** When a message from its parent, a stop or the lifetime limit comes before an
  agent's queued calls start, those calls are held back. They all read "Error (not_executed): Not executed: agent
  stopped or parent correction queued before dispatch.", so agents that should carry on read that they might be
  stopped. Each now names its cause. The one an agent actually reads says a message from its parent arrived first,
  that the call neither failed nor was stopped, and to reissue it only if it still fits that message (Odin 4.19).

## [1.2.2]

**The quota display, finished.** Linux, Windows and macOS.

- **"Limit reached" whenever the app stops using an account for its quota.** When OpenAI names the window that
  reached its limit, the app treats that window as limited until its reset, also when its percentage reads lower. The
  ChatGPT account list now says "Limit reached" for such an account instead of showing it as healthy. A 429 that the
  account's quota doesn't explain shows "Quota check failed" again (Odin 4.18.2, Odin #666).
- **No "Quota check failed" from a stale sign-in.** After the app sits closed for a while, the first quota check can
  meet an expired access token. It now refreshes the token once, the way replies do, and checks again; before, it
  showed "Quota check failed" until the next check (Odin 4.18.2).

## [1.2.1]

**Odin 4.18's prompt-cache fix on the desktop.** Linux, Windows and macOS.

- **ChatGPT requests reuse the prompt cache.** Each conversation sends its own random ID (a UUID the app generates)
  as the `session_id` header and as `prompt_cache_key`, so OpenAI's backend keeps that conversation's cached prompt
  on one machine. Before this, the app sent no such ID, and most follow-up requests inside a reply re-read the whole
  prompt: in a controlled test, no follow-up request reused any of the previous prompt, and with the ID every one
  reused all of it (90% of follow-up input cached; 91% was the maximum possible). Cached input is read faster, and
  OpenAI's Codex credit rate card bills it at a twentieth of the uncached rate (GPT-6.1 Sol); OpenAI doesn't publish
  how included plan limits count it.
  - Each conversation keeps its ID across replies, from history compaction before a reply to the reply after a
    skill hands off. Resetting a conversation's context starts a new ID, and IDs are kept in memory, so restarting
    the app starts new ones too.
  - A reply keeps the ID it started with, so a preserved request resumed after a context reset never joins the new
    conversation's cache (Odin 4.18.1).
  - Each spawned agent, loop and background task has its own ID for its whole run, as does each background
    reflection.
  - Image generation and the quota check send no ID.
- **An account at its usage limit no longer shows "Quota check failed".** The ChatGPT account list showed it under
  an account's "Limit reached · Resets …" line, because the quota check counted the 429 that an exhausted account
  answers with as a failed check. A 429 whose own quota shows the exhausted window, or names the reached limit, now
  counts as a successful check; one it doesn't explain still shows as a failure (Odin 4.18.1).
- **The app names itself on ChatGPT requests.** Every request to OpenAI's ChatGPT backend now sends
  `originator: odin` and `User-Agent: odin (<os>; <arch>)` instead of no originator and the HTTP library's default
  user agent. The browser sign-in link says `originator=odin` instead of `pi`.

## [1.2.0]

**Odin 4.17's agent vision on the desktop.** Linux, Windows and macOS.

- **Agents see images.** An agent that calls `analyze_image` now gets the picture as a real image, the way the main
  chat does. Until now it got an error saying image results were unsupported in spawned agents. The picture never
  enters tool result text, saved trajectories, the audit log or the agent's stored result. An agent on a model
  without vision still sends the image; if the provider can't take it, the request fails with the provider's own
  error, and there is no text fallback.
- **Agents drop images to fit a request only when it would otherwise fail.** While a request is being fitted, images
  the model has already seen are replaced, oldest first, by a one-line note:
  - when the context budget says the request won't fit and dropping seen images alone makes it fit;
  - when the provider reports a context overflow that no text compaction step can shrink;
  - when a Codex request would be over OpenAI's documented 512 MB limit. Such a request is never sent: it is fitted
    (seen images first, then text compaction, then unseen images) or the step fails with "Request exceeds the
    provider's size limit even without images".

  Images the model hasn't seen yet are left out, with a note saying so, only when nothing else makes the request fit.
  Ordinary history compaction, as before, can also summarize older steps that held images.
- **The repetition check counts pixels.** Looking at a file again after its picture changed is progress, not a
  repeated call.
- **A broken image result is a short error.** In agents, loops and scheduled steps, an image result that can't be
  delivered becomes a failed tool result, and its data never reaches the conversation, trajectories or audit log.
- **Scheduled steps that return images** post their text and `[N image(s) omitted from text output.]` instead of the
  image's base64 text.

## [1.1.1]

**Odin 4.16's reliability fixes on the desktop.** Linux, Windows and macOS.

- **Background-process commands no longer pick up stray text.** Odin filled in `manage_process` with six empty
  fields after a start's command. A model done with the command could not stop there, so a stray word, a period or
  even a second command ended up inside it: 3 of this app's first 6 process starts in testing. Each action now ends
  on its own fields. In Odin's live test this went from 14 of 60 to 0 of 60 starts (gpt-6-astra) and from 4 of 20
  to 0 of 20 (gpt-6.1-sol).
- **Knowledge and search reads are safe beside a write.** The knowledge store and the session archive store share
  one database connection across worker threads, and only writes were serialized. A list read beside a save could
  come back empty, and a saved archive could read back as missing. Every use of the connection now holds the store's
  lock.
- **The core stays responsive while knowledge is written.** Health, the `list_knowledge` tool, background tasks and
  imports read the knowledge store through a worker thread, and shutdown closes it there too, so a long write never
  stalls the core.

## [1.1.0]

**Odin 4.14 and 4.15 on the desktop, and a round of fixes.** Linux, Windows and macOS.

- **Hosts and checks (Odin 4.15 and 4.15.1):**
  - a check that `validate_action` runs on a Mac now uses macOS's own tools: launchd for services, the unified log
    for log checks (message text only), and a port check that needs no GNU tools. This covers the Mac Odin runs on
    and any host whose platform is macOS. Linux hosts keep their exact checks;
  - a log check reads the journal once. A read that fails is reported as an error, never as "not found";
  - a move in `apply_patch` that only changes a name's case now works where names ignore case (APFS on a Mac,
    NTFS on Windows). Another file, or a hard link under that name, still refuses before anything changes;
  - known-hosts files whose paths contain spaces, quotes or backslashes reach SSH as one file (Linux and Mac;
    Windows already did this);
  - a failed host test no longer reports a platform it never saw, and leaving a host's setup unfinished removes the
    trust file it made.
- **Tools (Odin 4.14):**
  - the command governor reads `rm`'s recursive and force options within their own command, so a path or a later
    command's flags no longer label a delete as recursive;
  - `fetch_url` retries once with a plain user agent after a 403 or 406;
  - `manage_list` can delete a whole list;
  - an aborted background task records every step it never ran as skipped;
  - history search results name the conversation they came from, and never return the asking request itself;
  - Codex account reloads follow each account, and its quota marks reset when its credentials change.
- **Settings (Odin 4.14):** about a hundred numeric settings now refuse out-of-range values when saved. A value
  already in your profile still loads, with a warning, and is never rewritten.
- **Work:** a card whose outcome can never be known (it ended without a record of how) can now be dismissed. Its
  history, audit entries and chat stay.
- **Fixed:**
  - after a crash or power cut during an install's bookkeeping, a leftover file blocked every later Linux package
    or AppImage update, and the Mac's start check, until removed by hand. Now it doesn't;
  - opening Odin again, or asking it to exit, while a packaged start was still checking its files was lost. Odin
    now does what was asked once the check finishes;
  - an Exit asked for while Odin was still starting ended it before its core had started, so the next install or
    update asked for a restart first. Odin now finishes starting its core (at most a minute), then exits cleanly;
  - on Linux, starting at login showed the window if it was last maximized. It now stays in the tray;
  - a loop that stopped itself ended without a notification. It now notifies, as a loop that runs out of
    iterations does;
  - notifications showed Markdown marks (`**`, backticks, links) literally. They now show plain text, as the chat
    does;
  - the engine reported its version as 0.0.0-dev. It now reports its release. The first start of a new version
    backs your profile up before any change, as the update guide always said, and keeps only the latest backup.
- **Smaller changes:** on a Mac, the window's shortcuts use ⌘ (⇧⌘F search, ⌘, settings, ⌘. stop). The governor
  setting now reads "Let your commands past the governor". Start at login on a Mac names the menu bar. Mac builds
  attach disk images with `diskutil`.
- See [Background work](docs/user/background-work.md) and [Updates](docs/user/updates.md).

## [1.0.10]

**Odin Desktop for macOS.** The first macOS release: a signed, notarized disk image for Macs with Apple silicon
on macOS 26 or later. The Linux packages and the Windows installer are rebuilt at 1.0.10 and behave as 1.0.9 did.

- **Install:** open `odin-desktop-1.0.10-arm64.dmg` and drag Odin to Applications. The app and the disk image
  are signed by Aaron Charpentier with his Apple Developer ID and notarized by Apple, so macOS opens them without a
  warning. Each start checks the files Odin ships inside the app, and refuses a damaged or changed copy.
- **The same Odin:** the same engine, tools and settings as on Linux and Windows, run locally: chats, tools,
  memory, knowledge search by meaning, schedules, agents and background work, hosts over SSH, MCP servers and
  skills, including skills with compiled Python packages. Computer use isn't available on macOS yet.
- **Background work:** each background command runs in its own session. Stop, Quit and cleanup stop that session
  as a best effort and say so: a program that detaches into a session of its own can outlive them.
- **Your tools:** commands run in bash, with Homebrew's folders and those in `/etc/paths` and `/etc/paths.d` on
  the PATH. Shell startup files such as `~/.zshrc` aren't run.
- **Your profile** lives in `~/Library/odin-desktop/default`, private to your account, and your provider and API
  credentials in your login Keychain. Dragging Odin to the Trash keeps both.
- **Quit and start at login:** closing the window keeps Odin running in the menu bar, and **⌘Q** quits. **Start
  Odin when you log in** is in Settings → General.
- **Updates:** quit Odin, then drag the new version over the old one. If Odin ended without confirmed cleanup since
  the Mac started, the new version asks you to restart the Mac first.
- See [Install on macOS](docs/user/install-macos.md).

## [1.0.9]

**Agent models save, and the list is compact.** Linux and Windows.

- **Fixed: agent candidates with their own reasoning effort didn't save.** Saving showed
  "agents.auto_model_allowlist.0.model: changed through settings.set", kept "Unsaved changes", and the choice was gone
  on return. Editing a model's description failed the same way. Both now save.
- **A compact model list:** each model is one line, with its description, its reasoning effort and its order. The full
  description, editing it, a thinking mode where the model has one, and any notes open with the row's details toggle.
- See [Settings](docs/user/settings.md).

## [1.0.8]

**Sign in from chat, and an agent model list that saves.** On first open, signing in happens right in
the chat. Choosing which models agents may use is now a checklist, and saving it works. Linux and
Windows.

- **Sign in from chat:** on first open, chat shows **Sign in to start chatting** with **Sign in with
  ChatGPT**. The sign-in link and code appear in the banner, and the message box takes focus once Odin
  is ready. **Use another provider** and **Import from Odin** go straight to their place in Settings.
  After **Set up later**, a note by the message box offers **Show setup**, and a message sent before
  signing in stays in the box instead of failing.
- **Agent models are a checklist:** with **Choose automatically**, **Models Odin can choose from**
  lists each model with a checkbox and the description Odin itself uses for it. With nothing chosen,
  Odin's default models show ticked, as the engine actually uses them. Tick, untick and reorder models,
  set a per-model reasoning effort, or replace a description with your own.
- **Fixed: saving automatic candidates failed** on every install with "The save outcome could not be
  confirmed", and nothing was saved: the page handed Electron a live list it can't copy. Every call
  from the page to the engine now sends plain data, and a test fails if any code skips that.
- **Fixed:** a reasoning-effort error stayed on screen after a later save succeeded.
- See [First run](docs/user/first-run.md) and [Settings](docs/user/settings.md).

## [1.0.7]

**A signed Windows installer.** The Windows installer, the Odin app and its uninstaller are now
code-signed by **Aaron Charpentier** through Microsoft's Artifact Signing. The Linux packages are
rebuilt at 1.0.7 and behave as 1.0.6 did.

- **Windows names the publisher:** the installer's Properties → Digital Signatures, and SmartScreen's
  **More info**, show Aaron Charpentier instead of an unknown publisher. SmartScreen can still ask
  first while a new release builds its reputation: choose **More info**, check the publisher, then
  **Run anyway**.
- **Smart App Control** still blocks Odin when it's on: some parts the app bundles, its Python
  runtime among them, aren't signed yet.
- **Checked on every release:** the release build checks each signature (valid, by the expected
  publisher, timestamped), and its install test checks the installer, the installed app and its
  uninstaller.
- **Updating from 1.0.6:** run the new installer while Odin is closed (**Exit Odin** from its tray
  icon), as before. Your profile and settings stay.
- See [Install on Windows](docs/user/install-windows.md).

## [1.0.6]

**Odin Desktop for Windows.** The first Windows release: a per-user installer for 64-bit Windows 11,
built and checked by its own release workflow. The Linux packages are rebuilt at 1.0.6 and behave as
1.0.5 did.

- **Install:** `odin-desktop-1.0.6-x64-setup.exe` installs for your account only, into
  `%LOCALAPPDATA%\Programs\Odin`, with a Start menu entry and without administrator rights. Nothing
  starts when it finishes. It refuses to run elevated (Run as administrator), and so does the app.
- **Unsigned:** the installer and the app aren't code-signed yet. Check the file's SHA-256 against
  `SHA256SUMS` first. Windows SmartScreen then shows "Windows protected your PC": choose **More info**,
  then **Run anyway**. Smart App Control, when it's on, blocks unsigned apps with no override, so Odin
  can't be installed there until it's signed.
- **The same Odin:** the same engine, tools and settings as on Linux, run locally: chats, tools,
  memory, knowledge, schedules, agents and background work, hosts over SSH, MCP servers and skills.
  Computer use isn't available on Windows yet.
- **Your profile** lives in `%LOCALAPPDATA%\odin-desktop\default`, private to your account.
  Uninstalling (Settings → Apps → Odin → Uninstall) removes the app and keeps the profile, as on
  Linux.
- **Start at login** is in Settings → General. Odin then starts hidden, in the notification area.
- **Updates:** run the newer installer. It refuses while Odin runs ("Choose Exit Odin from its tray
  icon"). After Odin ends without confirmed cleanup (a crash, or a power cut), installing and
  uninstalling wait for a restart of Windows, and say so.
- **Known limits** of this first Windows release are listed in
  [Windows install safety](docs/design/windows-install-safety.md#accepted-limits).
- See [Install on Windows](docs/user/install-windows.md).

## [1.0.5]

- **Fixed:** once an agent, task, loop or process had finished, the engine kept one CPU core at 100% until the app
  restarted. It now goes idle when the work ends.
- **Fixed:** an MCP server's tools never reached Odin in chats, even while Settings showed the server connected. Odin
  now sees and uses them.
- **Fixed:** knowledge search matched literal words only. It now uses the bundled search model and a full-text index,
  as Odin does. Documents saved before 1.0.5 are added to the full-text index at the first start, in one quick step.
  If the search model can't load, search still matches words.
- **Fixed:** the auxiliary (background) model didn't start with the app, so summaries and background follow-ups ran
  on the main model until its setting was saved again. It now starts with the app.
- **Fixed:** reminders, finished background tasks and loop alerts never raised a desktop notification. They now do,
  under the same settings as replies: off, quiet hours, muted chats and the focused window.
- **Fixed:** a text attachment over 4 MiB failed the whole message. The message now goes through with the part of the
  file that fits, as in Odin.
- **Settings → Models:** the auxiliary model is chosen from the model list, like the main model. New profiles start
  it on gpt-6.1-sol; existing profiles keep their choice.
- **Fixed:** a cron schedule with no time zone runs on UTC, but Settings → Work called it "Odin's time zone", and its
  Next preview ignored the zone you picked. It now says UTC, the preview uses your zone, and a new schedule starts in
  Odin's time zone (Settings → General).
- A refused schedule or outbound webhook says why (a bad time zone, cron or run time; an unknown event or a blocked
  address) instead of "Invalid method parameters" or "invalid webhook configuration". A password in a pasted URL is
  masked in that reason.
- **Fixed:** `analyze_pdf` was never offered, so its PDF reader never downloaded. It is offered now and downloads the
  reader the first time it runs.
- **Fixed:** Odin couldn't open his own browser screenshots. Each one is also saved privately in the workspace
  folder (`screenshots/`), as generated images are.
- **Fixed:** failed image, file, screenshot, knowledge, scheduling and agent tool calls showed a green check. They
  now show as failures.
- **Fixed:** after Stop, an interrupted wait stayed "running" in the chat. It now shows as stopped.
- **Fixed:** a background task left a frozen progress post and posted its results twice. Its result now comes once;
  its Work card shows the progress.
- **Fixed:** after a restart, a finished process in Work showed "(retained output)" instead of its command.
- Work keeps the newest 50 finished items of each kind and drops the finished items of a deleted chat. Older finished
  items are removed; an item whose outcome isn't confirmed stays until it is.
- A webhook-triggered schedule's Work card says which webhook it waits for, and why it can't run while incoming
  webhooks are off.
- Each day of a chat starts with its date (Today, Yesterday or the date), and a message's time shows its full date
  on hover.
- Chat titles are one line: line breaks and control characters become spaces, and a blank rename is refused.
- Turning a skill off says what happened ("Turned off. Odin can't use it until it's turned on again.") instead of
  Odin's tool advice.
- On Linux, Odin is listed under Development (Programming in most menus) instead of Utility (Accessories), so docks
  and window lists that pick an icon by category show a coding icon.
- **Settings:** every page now follows the layout of General and Models. Data and privacy, Work, Tools, Hosts, MCP
  and Skills use labelled rows with a visible label for every control, put their actions in the section header,
  and show Save or Cancel only when something changed.
  - Knowledge details: pick documents from menus instead of typing their names, with readable results and the full
    record a click away. Adding a document is its own section.
  - Learned context lists its entries, with Edit and Delete in place.
  - Memory lists keys and values in aligned columns, and its editor is a bordered form.
  - Records lists trajectory files by name; choosing one fills in the file name. Closing SSH connection pools says
    what it closed.
  - Settings that can be left unset offer Default, so you can go back to the default.
  - Counts read "1 chunk", not "1 chunks". Tables no longer squeeze short cells to a letter per line.

## [1.0.4]

- **Fixed:** a schedule Odin set up in chat didn't appear in Work until its first run (or until Settings → Work was
  opened), so it had no Pause or Cancel there. Work now shows it as soon as Odin creates it, and a schedule Odin
  pauses or deletes in chat changes in Work right away. Schedules saved before 1.0.4 appear when the app starts.
- **Fixed:** the `/status`, `/usage` and `/reload` reports showed Markdown marks such as `**`. Their headings are bold
  and file names show as code, as in Odin's replies on Discord, and each line keeps its layout.

## [1.0.3]

- **Your name and picture in chat:** Settings → General → Your profile. Your messages show them instead of "You",
  and Odin calls you by that name.
- **A picture for each personality:** Settings → Personality. Replies show the active personality's picture, so a
  custom personality such as Clippy can have its own face. Without a picture, the Odin mark stays.
- Pictures stay on this computer. The app crops a PNG, JPEG or WebP image (up to 2 MB) to its centred square and keeps
  a 256 × 256 copy in your profile. Odin and the model never see your pictures.

## [1.0.2]

- **Fixed:** the "unknown outcome" line under a task, and the status bar count, never went away. They now have a
  Dismiss button. Dismissing hides the notice only: the actions stay unknown and are never repeated.
- **Fixed:** Odin couldn't look at an image he had just generated. Each generated image is also saved privately in
  the workspace folder (`generated-images/`), and Odin is told where, so he can describe it or post it again.
- **Fixed:** a one-time schedule that had run stayed under Scheduled in Work, shown as still running. It now moves to
  Finished with its run's result. A deleted schedule moves to Finished too: `cancelled` if it never ran, otherwise
  its last run's result, or `unknown` when that result was never recorded. Schedules deleted, and one-time
  schedules that finished, before 1.0.2 show as `unknown`, because their last run can't be confirmed.
- **Fixed:** Settings, Records reported "unhealthy" with chat history, knowledge, the scheduler, loops and agents "not
  initialised" while all of them worked.
- **Fixed:** some tool calls, such as `schedule_task`, showed no details when expanded.
- **Fixed:** `/status` and Settings showed the engine as 0.1.0.dev1. They now show the release number.
- Notices, Steer and Stop lines and task outcome lines line up with the messages, and Steer and Stop lines go away
  when their task ends. A stopped task no longer says so twice.
- While Stop waits for a running step to finish, the button and the working line name the step and how long it has
  been running.
- Work cards show what each item is, a plain state, local times, the result or last error, and their buttons, without
  internal identifiers.
- The window no longer scrolls past the bottom of the app.
- Tool rows no longer repeat the tool name.
- Every line in the engine log starts with its date, time, level and source.

## [1.0.1]

- **Fixed:** a saved personality, such as one brought over with Import from Odin, applied only until the app
  restarted. After a restart Odin Desktop answered as Odin again. Saved personalities now apply from the first
  message after every start.
- The chat names the assistant after the active personality: replies, the message box, the empty chat, the working,
  Steer and resume text, and their screen-reader announcements use its name, for example Clippy. The window title
  and the tray still say Odin.
- Settings, Personality lists saved presets by their own names, so presets that share a display name can be told
  apart.
- Settings, Models: each automatic agent candidate has a description field, as in Odin's own settings. It tells
  automatic selection which tasks suit that model, and it saves with the other agent settings.

## [1.0.0]

The first release of Odin Desktop, a desktop app for [Odin](https://github.com/Calmingstorm/Odin),
the self-hosted AI execution agent. It runs Odin's engine on your own computer with a
profile of its own, with or without an existing Odin install.

- Chat with Odin's local engine, search conversations, attach files, keep knowledge,
  and save results. Follow tool activity and use Stop, Steer or Resume with explicit
  outcomes rather than treating a submitted request as completed work.
- Manage providers and models, tools, managed SSH hosts, skills and MCP servers,
  memory and records. Run background work, schedules and stored reports from the app.
- Settings are plain-language pages rather than raw configuration keys. Switch the
  main model and its reasoning level from the header. The window remembers its size
  and position, and first-run setup appears only until it is done or skipped.
- **Import from Odin** (Settings, General, Support and advanced) brings memory, skills,
  MCP servers, personality, managed hosts and model settings over from an Odin install,
  using its admin API token for that import only. It never replaces anything that
  already exists. Skills that are off in Odin arrive off and MCP servers arrive switched
  off. Secrets Odin never returns, such as API keys and MCP environment and header
  values, have to be entered again. A host is added once Odin Desktop's own SSH key
  can sign in to it.
- The app is supported on **Cinnamon/X11, GNOME/Wayland, KDE/Wayland and Hyprland**.
  Closing the window leaves Odin running; use Exit Odin to stop it. Login startup
  is optional, and shutdown, reboot and logout request bounded orderly Exit.
- **Computer use is supported on X11 only, at parity with Odin.** Wayland computer
  use is planned for **1.1**; until then the app refuses it with guidance. App
  support on a Wayland desktop does not imply mouse/keyboard automation support.
- Linux x86-64 **unsigned `.deb` and AppImage** packages bundle the normal runtime;
  on Arch and other distributions without `.deb` support, use the AppImage.
  Verify the supplied SHA-256; it is not a publisher signature. AppImage still
  requires compatible FUSE and user-namespace/sandbox policy; use the `.deb` where
  supported if AppImage startup is refused. Do not disable the sandbox.
- PDF support is downloaded automatically on first use, pinned by hash. If that
  download fails, a later use can retry.
- Install and upgrade manually through your package manager or by replacing the
  AppImage after clean Exit. The app can check for release notices, but does not
  download or install updates, restart itself, or replay work after an upgrade.
  Its profile stays separate from an existing Odin installation.
- Planned for **1.1**: Wayland computer-use integration and the remaining native
  harness follow-ups. The [user guides](https://github.com/Calmingstorm/Odin-Desktop#user-guide)
  cover installation and recovery limits.

## [0.1.0]

Unreleased desktop candidate. These are curated rehearsal notes, not acceptance
or publication authorization.

- Electron desktop application with local core integration and explicit settings.
- Linux x86-64 `.deb` and AppImage candidates with a bundled runtime.
- Ownership and alongside-installation boundaries separate this product from an
  existing Odin installation.
- Installation and upgrades remain manual user actions. No in-app downloader,
  installer, update feed or automatic restart is introduced.

The current publication gate is the
[Linux release checklist](docs/release/linux-v1-checklist.md), which supersedes
the earlier Phase 3/4 release procedure.
