# Desktop agent turn map

**Queue creates another request. Steer supplies input to this one. Stop signals cancellation.**
None of their command replies is a model response. This traces the `desktop/tool-activity`
working tree, including its renderer and Desktop adapter changes, not the fixture core.

## From the composer to a worker

1. In `app/src/renderer/src`, `components/Composer.vue` → `stores/composer.ts:sendBox` →
   `store.ts:send` requires an authoritative view. With a running request, Enter defaults to
   Steer and Ctrl+Enter to Queue (swappable in `composer-shortcuts.ts`). Files and voice
   notes force Queue. Without a running request, send is an ordinary submission.
2. `app/src/preload/index.ts` → `main/ipc.ts` (schemas in `main/schemas.ts`) →
   `main/broker.ts` → `src/desktop/ipc.py:IpcServer._serve` → `core.py:CoreService.dispatch`.
   The broker uses the submission/control UUID as command ID. `commands.py:CommandJournal.execute_async`
   reserves it before awaiting admission. Reconnect resends unanswered frames with the **same ID**;
   a pending receipt is unknown, not permission to repeat the action. The socket awaits these
   commands in order, not the whole turn.
3. `src/desktop/requests.py:RequestService.handle_async` checks for resume first (below).
   Ordinary `submit` binds `client_submission_id` to the payload, adopts attachments, inserts
   a generation-1 `queued` request, commits the user message and emits `request.queued` in
   one transaction. `accepted` means admitted. The visible `message_id` differs from
   `EngineRequest.id` = `request_id`, the last component of `TurnKey('conversation', cid, rid)`.
4. After commit and at startup, `after_commit` schedules at most one drain per conversation.
   `_drain` holds `channel_state.lock_for(cid)` **across the drain**, selects by `created_at,
   request_id`, checks for running/stopping foreground work, pins context, emits `request.started`
   and awaits `_execute`. Different conversations can overlap. A follow-up is visible immediately
   but `_seed_session_context` excludes still-queued requests; the worker uses context at start.

## One foreground turn

`_execute` binds Stop before attachment preparation. `src/desktop/services.py:EngineServices.run`
adds the processed user input; `_run_turn` builds prompt, task history and media. `build_engine_services`
wires `_DesktopToolRunner`, a detail-tracking subclass of **`src/discord/tool_loop.py:ToolLoopRunner`**.
`run` → `_prepare_chat_turn` binds the steering inbox and calls back to `RequestService.admit_turn`.
The turn ledger is separate from the Desktop queue. Disabled or failed-open storage at startup
allows uncheckpointed turns; an attached store subsequently unavailable blocks admission.

- `_run_with_guards` → `_run_chat_iterations` starts at zero or the restored iteration, bounded by
  `tools.max_tool_iterations_chat` (schema default 500). Each iteration captures serving identity
  and context budget, compresses as needed, then `_call_llm` uses `src/llm/recovery.py:generate_with_recovery`
  → `src/discord/llm_gateway.py:call_with_tools` → `client.chat_with_tools`. Physical retries
  refresh scoped tools; the provider lock does not span network I/O. An iteration is not a request generation.
- After cancellation and stuck checks, **no parsed calls** goes to `_finalize_or_retry`:
  validation, response guards and completion classification can require another iteration.
- With calls, append the assistant blocks. `_execute_tool_calls` uses `asyncio.gather` with
  per-call timeouts: siblings overlap, results return in call order, and all settle before a
  sibling exception propagates. `_run_one_tool_captured` checks parsing and permissions before
  native, MCP or executor dispatch. With `src/turn_state/durability.py` enabled: prepare intents
  before execution, mark running before effects, settle each operation, then `_post_iteration`
  checkpoints the paired results and validation/media state on the continuing path.
- A qualifying all-skill batch can exit to `EngineServices._handoff` for a separate direct reply.
  On return, `_execute` commits `_finish` **before** guarded `send_reply` and `record_result`.
  A terminal event can precede the answer; blank text without files produces no bubble.
  Publication failure does not reopen execution.

## Where a steer can miss

`src/desktop/controls.py:ControlService._stop_or_steer` checks owner, conversation, request and
generation (`stale_binding` on mismatch). Even `running` can return `closed`: preparation before
inbox binding, cancellation, final save, handoff, or the 128-sequence limit. Main caps input at
4,000 characters. The core records `queued` and sequence before synchronously calling
`src/discord/channel_state.py:request_steer`. The FIFO is **process-local**, not a follow-up.

`_ChatTurn.drain_inbox` appends `user` blocks with `human_steer` provenance and sequence, after
pending agent reports. These are the five checks in `tool_loop.py`:

| Check | Effect if consumed |
| --- | --- |
| Entry before stuck judgment; each iteration head after the stop check | Checkpoint before generating. |
| No-call response before finalization | Discard stale answer and replan. |
| After awaited completion classification | Discard stale verdict without spending continuation budget. |
| After the entire continuing tool batch and its checkpoint | Replan before wait judgment or skill handoff. |

**No drain between a tool-bearing model response and dispatch**, between siblings, or inside
provider retries. A correction during generation can therefore arrive before tools start yet
be read only after they run. It neither interrupts a wait nor undoes effects or validation.
`consumed` means appended, not acted on: Stop, checkpoint failure or `_finalize_steer_cap_hit`
can prevent another generation. A second steer during the last guard checkpoint can close unused.

Normal finalization closes admission synchronously before saving. Stop, error, suspension and
cleanup discard pending items. `steer_notifications.py` notifies asynchronously, best effort;
`settle_steer` matches command, request, generation and sequence. A replay can still answer
`queued` after a `consumed`/`closed` event. `store.ts:advance` prevents regression. Immediate
refusal keeps the draft; uncertain delivery clears the submitted text and tracks its ID.
Restart closes outstanding queued steers. `run_resumed` seeds a **new** inbox only from
checkpointed consumed sequences.

## Stop and recovery

- `store.ts:stop` targets the running generation. Core `_stop` can also cancel queued work
  directly. For active work it persists `stop_requested`, then `request_stop` sets the event.
  `DesktopChannelState` carries early Stop across rebinding. Recovery races provider attempts
  and sleeps against Stop; `_run_one_tool_with_timeout` races effect-free observations, not
  arbitrary mutations. `_stopped` also signals this turn's agents. `requested` is not `confirmed`:
  the latter requires the confirmed waiter after settlement. Cancellation is terminal.
- Capacity exhaustion can suspend a durable turn. Restart maps running/stopping rows to
  `interrupted`, not queued. The Resume button targets the latest settlement when idle;
  submitted bare `resume`/`continue` (case-insensitive, trailing periods or exclamation marks)
  searches suspended/interrupted rows, preferring the owner then newest. No match means normal
  submission; a match refuses attachments and never falls back to fresh execution on failure.
- `_resume` takes the conversation lock, checks binding, busy state, checkpoint and effects.
  `src/discord/turn_resume.py:TurnResumeManager._validate_and_rebuild` verifies original input,
  restores state, refreshes permissions/tools, repairs pairs and acquires the lease. Unknown
  effects block continuation; acknowledgement only hides the warning. Optional capacity-based
  auto-resume also checks session/context freshness. `launch_resume` runs `run_resumed` under
  the same conversation lock with the same request ID and incremented Desktop generation.

## What the UI can observe

- `CoreService._flush_publications` publishes committed outbox frames in sequence. Broker cursor
  replay → `main/index.ts` → preload → `store.ts:applyEvent/applyToView`; reset reloads snapshots.
  Events held while loading apply only above the snapshot watermark. `request.queued` lacks a
  message ID; join `message.committed` by request. A late command receipt is a separate path.
- `RequestService.observe_tool_event` maps audit `tool_start/tool_end` to `tool.started/settled`,
  not model proposals. Pair by request + invocation ID, **not** name, order or generation
  (absent on these frames). Start follows permission checks but precedes `before_tool`;
  ordinary end audit precedes ledger settlement and saved detail. `tool_details.py` exposes
  authorized pending inputs, not streaming output. `ToolActivity.vue` retries early reads;
  missing outcome displays running while live, otherwise stopped, not proof of cancellation.
- `delivery.py:set_status` only counts tasks. `request.throttle` reports the earliest active
  retry boundary, not ticks. Optional `src/discord/live_updates.py` notes (default off) require
  a single `Update: ` line alongside tool calls. Released at first real dispatch, they can merge
  or be dropped on steering/close. `send_update` commits role `update`, not another prompt.
- `transcript.py:with_activity` and `_snapshot_tools` rebuild from the outbox. `chat-timeline.ts`
  groups adjacent same-request calls and notes in collapsed activity; steers stay outside at
  admission, not consumption. Settlement changes status, not position.

## Separate owners and sync boundary

`src/discord/native_tools/agents_tasks.py:_handle_spawn_agent` registers background work outside
the foreground slot. `src/agents/manager.py:AgentManager.spawn` applies a per-conversation limit;
`_run_agent` uses its own recovery and **serial** `tool_cycle.py:execute_cycle`. `work.control`
→ `src/desktop/work.py` → `AgentManager.send` targets that agent's inbox, which can wake its
child wait. Chat steering does not. Autonomous loops use `ToolLoopRunner.run_autonomous`.

At inspection `HEAD`, `origin/master` (Uncraftbar/Odin-Desktop) and local `upstream/master`
(Calmingstorm/Odin-Desktop) pointed to `22140674`. No fetch implied. **Calmingstorm/Odin** is
the separate engine source: `maintenance/baseline.md` pins 4.13.0; `CHANGELOG.md` records later
ports through 4.46.1. Follow [maintenance](maintenance.md), not a directory replacement.
Keep presentation in `app/` and `src/desktop/`; compare retained runner and durability changes
separately. Check [protocol](protocol.md), `tests/test_desktop_requests.py`,
`tests/test_desktop_control_core.py`, `tests/test_chat_steering_{runtime,resume,notifications}.py`
and `app/test/renderer/{store,message-list,tool-activity}.test.ts` when changing these boundaries.
