# Background work

## Find the original work

Conversation requests have their own state in chat. Select the original
conversation to inspect its current request, replies and tool activity. Use its
**Stop**, **Steer** or **Queue** controls as described in
[Chat and results](chat-and-results.md#steer-queue-stop-and-resume).

In chat, open **Work**, then select **Refresh** to fetch the current list.

- **Agents** lists agents under the conversation that started them. Choose one to
  read its task, its steps and its answer, to steer it or to stop it. **Parent
  chat** opens the conversation that started it. An answer marked **Sent back for
  more work** was not accepted as finished.
- **Other work** lists tasks, loops, workflows, processes and schedules under
  **Running now**, **Scheduled** and **Finished**, with the kind, state, details
  and offered controls on each row. Empty sections are hidden. Paused rules stay
  in **Scheduled**.

**Finished** is not a promise that resources were released or external effects
were undone. Read the row's **Settlement**, especially any warning that release
is not confirmed.

**Open conversation …** returns to the work's conversation where that link is
available. Closing the Work column does not stop anything. **Settings → Work**
also lists schedules and running work. **Unavailable** doesn't mean the list is empty.

In a smaller window the conversation list makes room while Work is open and comes
back when you close it. In a narrow window Work covers the chat; close it or press
**Escape** to return.

| Kind | Meaning | Limit |
|---|---|---|
| Task or workflow | A chain of steps. The card shows progress, such as **Step 2 of 3**. | Cancel does not undo completed steps. |
| Agent | A separate reasoning worker, possibly with child agents. | Steer can be queued before the agent reads it. |
| Loop | Repeated reasoning cycles with a limit or stopping condition. | Stop prevents future cycles, not past effects. |
| Process | A tracked command on its original host. | A Stop request or missing PID alone does not prove all descendants or effects are gone. |
| Schedule | A saved time, recurring-time or event rule for a supported action. | Pause changes future firing, not an already-running action. |

**Waiting** on an agent with **OpenAI is busy** means the agent is still
running. The countdown shows when it will try again. Agents and loops normally
wait and retry on the same account. You can still **Cancel** a waiting agent.

If every run of a loop fails, its card says **Failed** and shows the last
error. If some runs succeeded but the last failed, the card can say **Done**.
Read the ending on the card to see what failed.

Use only the controls offered for that exact row. Records are bound to the
original owner, conversation, run and generation, not just a reusable name or PID.
There is no universal Pause, Undo or Restart for every kind of work. A stale
control must not be used to target a similarly named successor.

## Read the receipt, not just the button

| Wording | Meaning |
|---|---|
| **Sent**, or waiting for confirmation | Dispatched and awaiting a receipt, not proof of execution or completion. |
| **Queued** | A follow-up waits for its turn, or steering waits to be read. |
| **Consumed**, or Odin has read it | Steering was read at a safe boundary, not proof of success. |
| **Confirmed** | The particular control was acknowledged. For Stop, the target turn settled; external effects are not undone. |
| **Unknown** | The outcome cannot be established and may already have happened. Not a safe-to-retry failure. |

Read which request and operation a receipt names. A host or helper acknowledgment
does not prove the receiving application made the intended change.

Work controls may first say **requested**, then **done** for that particular
operation, or **no longer offered** when the target no longer applies. Read the
later work state and settlement too. Agent **Steer → Send steer** sends guidance
to its inbox once; **queued** is not **consumed**. A queued chat follow-up is a
separate future request, not steering for the current one.

For **waiting for Odin to confirm** or **outcome unknown**, do not create another
task or repeat the action under a new name. The app can settle the original
command's late receipt without dispatching it again. Refresh or reopen the
existing record, then follow [Recovery](recovery.md#when-a-command-or-effect-is-unknown)
if it remains unresolved.

## Manage a schedule

1. Open **Settings → Work → New schedule**. **Ctrl+,** (**⌘,** on macOS) opens
   Settings.
2. Enter a description, select an existing destination under **Reports in**, and
   choose the action and timing. For a disk and memory summary from your hosts,
   choose **Digest**. **Once** uses this computer's local clock and must be in
   the future. **On a schedule** uses a cron expression. **Time zone** starts
   with the zone in **Settings → General**, or this computer's if none is set.
   Clear the field to use UTC.
   Resolve warnings about nonexistent or repeated local times before saving.
   **On a webhook trigger** is event-based, not a timer; configure the inbound
   source separately in the ingress section. An outgoing Webhook action is not
   an inbound listener. Do not put credentials in descriptions, commands or URLs.
3. Check **Next** in the cron preview, then select **Create**. The preview
   shows up to five dates in the chosen time zone. If fewer remain, it says how many.
4. On an existing row, **Pause/Resume** changes future timing. **Run now** requests
   a new execution, even if the rule is paused; it is not a history refresh.
   **Runs** reads existing history. **Edit → Save** changes the rule. An inert
   one-time rule needs **Set a new time** where offered before it can run again.
5. **Reset failures** clears failure/retry bookkeeping, not an unknown effect.
   **Delete…** removes the rule, not completed effects or a running action.

**Next retry** means Odin plans to try a failed run again. Regular runs wait
for the retry. A **Suspended retry** isn't counting down to an automatic run.

A cron expression can end, for example when its seventh field limits the years.
After the last run settles with no retry left, the row says **Ended** and
**No more scheduled runs**. This also applies to a finished one-time schedule.
**Ended** tells you about timing, not success. Check **Runs** for the result.

The run history distinguishes **Succeeded**, **Failed**, **Not run** and
**Unknown**. Read the error and recovery text, not just the label. In particular,
**Unknown** may mean the action started but its completion was not recorded.

The current deletion dialog says that history goes with the schedule, but the
core retains schedule history after deleting its definition. Do not use deletion
as an erasure procedure. The deleted row's **Runs** control is no longer available.

## Background recovery

Refresh the original Work record or read **Settings → Work → Runs** for the
original schedule before using another control. Review its
conversation, errors, missed-run observations and settlement. Runs reads history;
Run now executes. Pause does not stop an already-dispatched effect.

Restart and Reset failures do not settle a previously unknown run. Interrupted
run history retains that uncertainty; effectful one-time rules can become inert
and require new timing. Future recurring slots are separate from the old run,
not retries proving it finished. Do not run the action again until its original
effect has been reconciled. An ordinary missed action after sleep is different:
it was not automatically replayed and waits for an explicit run.

Stopping loops, cancelling workflows or terminating processes does not undo
completed steps. Do not delete locks, receipts, journals or cleanup records to
make an error disappear. Follow [Recovery](recovery.md) for unresolved effects.

A card that ended **Unknown** or **Interrupted**, with nothing left that could
settle it, offers **Dismiss** once you have reconciled it. Dismiss only removes
the card from Work: the run's history, the audit log and its conversation keep
what happened, and nothing is retried.

## Close, sleep and Exit

**Closing the window is not Exit.** It hides the window while the app and owned
core continue running. Reopen with the launcher or tray's **Open Odin**. Without
a tray, the launcher still works.

To stop the app, choose **Odin → Exit Odin**, press **Ctrl+Q**, or use the tray or
launcher Exit action. Wait for the shutdown outcome. The app does not install an
independent scheduling service; start at login launches the app itself.

Orderly system shutdown, reboot and logout also run Odin's bounded Exit first.
This does not make a crash, power loss or unconfirmed cleanup
an orderly stop. Unknown cleanup remains unknown on the next start and is not
labelled undone. Exit while the core is still starting waits up to five seconds
for the core (#96); if it never becomes ready, the cleanup is recorded as unknown.

Do not expect local work to execute while the computer is asleep or the app is
exited. Remote effects already started may continue independently. A later
connection does not prove interrupted work completed or that an uncertain action
is safe to repeat. Use the original conversation and recovery records.

### Missed runs after wake or restart: D12

- Overdue reminders and digests get **one catch-up notice** per rule, not a
  burst of every missed run.
- Missed actions, including checks and workflows, wait for an explicit user run.
  There is no automatic catch-up workflow replay. Recurring rules move past the
  missed slots; missed one-time actions do not secretly execute later.
- A forward clock jump can make a slot overdue like sleep. A backward jump can
  change the wait for a future slot. Read the stored history and missed-run text
  before choosing Run now; wall-clock displays are not proof of execution.
- An uncertain run that may already have started is not an ordinary missed slot.
  Resume, a new launch or Reset failures does not resolve its effects.

Ordinary running ticks have a lateness grace. Missed-slot counting is bounded
after long downtime, so a catch-up notice is not an exact lifetime count.

D12 is shipped. Native observations recorded on 2026-10-07 cover Cinnamon/X11,
GNOME/Wayland and KDE/Wayland: catch-up reminders, missed checks not run, and no
execution while exited. Those observations used earlier composed candidates,
not one package built from current integrated main. The
[Linux release checklist](../release/linux-v1-checklist.md) defines the current
candidate gate, replacing the earlier Phase 3/native matrix. These observations
do not prove every lifecycle path or native input backend; #97 and #98 remain
harness follow-ups for 1.1.

## Foreground computer use is not background authority

The merged foreground binding ties computer authority to an admitted live chat
request, not an agent, workflow, schedule or Work row. Background work cannot
acquire it. A resumed request has a new input lineage; it cannot reuse old consent
or observations. Since 1.10.0 an X11 task pauses when a reply ends; only the next
foreground request in the same conversation that needs the screen resumes it, with
fresh pixels, never background work.

For **1.0.0**, the app supports Cinnamon/X11, GNOME/Wayland, KDE/Wayland and
Hyprland. **Computer use is supported on X11 only, at parity with Odin**.
Wayland computer use is planned for **1.1**; until then the app refuses it with
guidance. **Settings → Records → Computer use** reports management readiness
and any foreground refusal reason. Its status and reconciliation controls are
not a Start or Resume input procedure, and a configured backend does not grant
consent. Follow
[Computer-input safety](recovery.md#computer-input-safety), especially when release
is unknown. Never use background work or another backend to bypass it.

## Stored results and expiry

A conversation summary, report reference and full tool evidence are different
records. Tool output's **Kept until** time is the latest it stays. Full
retained tool evidence lasts up to **24 hours**, has storage limits and access
checks on each read; when that storage is full, the oldest goes sooner. Reading
does not extend retention, and not every result is kept in full.

Use the offered reading or file-saving controls before expiry if you need a
private copy. A saved copy is your responsibility. A summary or receipt remaining
in history does not prove the original bytes are available.

Stored report paging is available in the real core. On the named report, use
**Previous**, **Next**, **Copy page** and, after a page-loading error, **Retry**.
These read the saved result and never rerun its check. Copy page copies only the
displayed page. There is no report **Save as…** operation to infer from file cards.
A rendering failure is not permission to repeat the producer.

Report snapshots do not use tool evidence's 24-hour lifetime. They are bounded,
checked against current profile-owner authorization and removed with their
conversation. An unavailable or invalid stored report may leave a reference in
history without readable pages. There is no promised universal 30-day period or
permanent retention.

Expiry, quota or access refusal cannot be repaired by repeatedly paging. Running
the producer again is a new action, not recovery of its old output.
