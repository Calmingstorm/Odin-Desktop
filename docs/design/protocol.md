# Protocol v0: app ↔ core

Owner: Claude (draft); reviewer: Odin, who implements the core side in Phase 2. This is the concrete encoding of
[`core-contracts.md`](core-contracts.md) sections 3, 4 and 7. Where this file and the contracts disagree, the contracts
win, and this file is fixed.

**Who talks to the core.** Only the app's main process. The window never connects to the core.

## Transport

- **Socket.** A Unix domain socket at `$XDG_RUNTIME_DIR/odin-desktop/<profile_id>/core.sock`. The directory is `0700`
  and the socket is `0600`, both owned by the user.
- **Who creates it.** The core creates it. Before replacing an existing socket file, the core probes it: if a live core
  answers, the new core refuses to start.
- **Peer check.** The core verifies the connecting peer's uid (`SO_PEERCRED`) equals its own.
- **Credential.**
  - **What:** a profile-scoped token, 32 random bytes in hex.
  - **Where:** `$XDG_CONFIG_HOME/odin-desktop/<profile_id>/ipc.token`, mode `0600`.
  - **Created by** the app (main process) on the profile's first start. The core is started with the token file's path,
    never the token itself.
  - **Exposure:** it never appears in arguments, environment variables, logs or the window.
- **Parent link.**
  - The core's stdin is a pipe held by the app. End-of-file on stdin means the app is gone: the core then shuts down in
    order and exits.
  - The core never daemonizes or detaches. That is the parent-loss containment baseline. Qualified containment is
    added in Phase 3.

## Framing

- **Frame format.** A 4-byte unsigned big-endian length `N`, then `N` bytes of UTF-8 JSON encoding one object.
- **Size limit.** `N` must not exceed `max_frame` (default 4 MiB, announced by the core in `welcome`). A larger frame is a
  protocol error, and the connection closes.
- **No binary data in frames.** Files move as core-issued references fetched by bounded commands. Those commands arrive
  in later minors.

## Messages

Every message has a type field `t`. An unknown `t` is a protocol error. Unknown fields are ignored.

**App → core:**

| `t` | Fields |
|---|---|
| `hello` | `protocol: {major, minor}`, `client: {name, version}`, `profile_id`, `token`, `features: []` |
| `req` | `id` (client command ID, a UUIDv4), `method`, `params` |
| `ping` | `n` |

**Core → app:**

| `t` | Fields |
|---|---|
| `welcome` | `protocol: {major, minor}`, `core: {instance_id, version}`, `profile_id`, `capabilities: []`, `features: []`, `max_frame`, `event_high: <cursor>` |
| `res` | `id`, then either `ok: true, result` or `ok: false, error: {code, message, disposition}`. If the command changed the settings, also `settings_change: {previous_rev, rev}`: the revision it started from and the one it led to. |
| `evt` | `seq`, `cursor`, `type`, `entity: {kind, id, rev?}`, `at` (UTC ISO-8601), `payload` |
| `pong` | `n` |
| `bye` | `reason`. Sent before the core closes a connection on purpose. |

## Handshake

1. The app connects and sends `hello` within 5 seconds.
2. The core checks four things: the peer uid, the token (in constant time), the protocol major, and the `profile_id`.
   - **If all pass,** it answers `welcome`.
   - **Otherwise,** it sends `bye` with a reason (`unauthorized`, `incompatible` or `wrong_profile`) and closes.
3. After `welcome`, the app may send `req` frames. Events flow only after `events.subscribe`.

## Windows: the named pipe and the sealed session

Windows replaces the transport and the handshake's credential check. Framing, messages, methods, events and delivery
rules above are unchanged. The engine side is `src/desktop/platform/windows_ipc.py` and `src/desktop/ipc_auth.py`; the
app side is `app/src/main/windows-session.ts` and the broker. `tests/fixtures/windows-session-vectors.json` binds
both implementations byte for byte.

**Endpoint.**
- A named pipe: `\\.\pipe\odin-desktop-<first 16 hex of SHA-256(user SID)>-<profile_id>`. The core accepts only this
  name for its profile (`--socket`).
- The core creates it as the first instance of its name, so a squatter makes the core's start fail rather than sit in
  front of it. It rejects remote clients, works in byte mode, and has a protected DACL that admits only the user.
- The core and the engine's own clients check the user SID of the process at the other end, from the OS
  (`GetNamedPipeClientProcessId` / `GetNamedPipeServerProcessId`), before anything else. That is an owner check, not
  proof of the exact core process.
- The app's broker doesn't obtain the server's SID: Node has no API for it, and the design rules out a native
  module. Its boundary is the session below. The core proves it holds the token before the app answers, every frame
  after the proofs is sealed, and nothing reaches readiness or is re-sent before the authenticated welcome.
  - Token possession authenticates the session, not a process or an executable.
  - A foreign listener can receive the hello, its nonce and the non-secret negotiation fields, but never the token.
  - The core's first-instance creation stops one takeover (a squatter makes the core's start fail), not every
    failure or denial of service.
- A refused session tells the window why ("Could not authenticate Odin's core: …"). The window never says another
  program holds the pipe unless the core's own first-instance failure shows it.

**Session (always on Windows; there is no fallback and no plaintext mode).**
1. `hello` carries no `token`. It carries `auth: {v: 1, client_nonce}`: 32 fresh random bytes, as 64 lowercase hex.
   A token-bearing hello is refused with a plain `bye` (`unauthorized`).
2. The core answers `challenge`: `server_nonce` (32 fresh bytes), the selected `protocol`, `max_frame`,
   `core: {instance_id}` and `server_proof`.
3. The app checks the server proof, then sends `proof`: `client_proof`.
4. From then on every frame in both directions is sealed; `welcome` is the first sealed frame. The app becomes ready,
   re-sends unreceipted commands and renews its subscription only after the sealed `welcome` opens.

Before the proofs, frames are capped at 4 KiB, and one 5-second deadline covers the whole exchange. Anything early
(a `welcome`, `res` or `evt` before the proofs, a duplicate or reordered proof, a request before authentication)
closes the connection.

**Encodings.**
- A string is a 4-byte big-endian byte length and its UTF-8 bytes. An integer is 8 bytes big-endian unsigned. A list
  is a 4-byte big-endian count and its items. The nonces are their raw 32 bytes.
- **Transcript:** SHA-256 over, in order: the label `odin-desktop/windows-session/v1`; the auth version; the offered
  major and minor, then the selected major and minor; the client name and version; `profile_id` and the endpoint
  name; the client nonce and the server nonce; `core.instance_id`, `max_frame` and the features list.
- **Keys:** HKDF-SHA256 with the token's 32 raw bytes as input and the client nonce followed by the server nonce as
  salt. Three 32-byte outputs, each with its own `info` (its label, then the transcript hash): `proof`, `c2s`, `s2c`.
- **Proofs:** HMAC-SHA256 under the proof key over `server proof v1` or `client proof v1` followed by the transcript
  hash, sent as hex and compared in constant time.
- **Sealed frame:** the 4-byte length `L`, an 8-byte big-endian counter, then the AES-256-GCM ciphertext and its 16-byte
  tag. The 12-byte nonce is `ODW`, a direction byte (`0x01` app to core, `0x02` core to app) and the counter; the AAD
  is that nonce followed by `L`. `L` lies between 24 and `max_frame` + 24 and is checked before the body is read.
- **Order:** each direction counts from 0. A receiver accepts only the next counter and advances only after the tag
  verifies. Any failure closes the connection. A connection closes and re-handshakes before 2^32 frames or 2^36 bytes
  in either direction; a nonce and key pair is never reused. A reconnect uses fresh nonces and keys.

**What the session proves.**
- Independently expected by both sides: `profile_id` and the endpoint name.
- Authenticated as a claim: `core.instance_id`.
- Proven: the peer holds this profile's token. A same-user relay can drop or delay sealed frames but can't read,
  inject or reorder them. Same-user code is outside the boundary, as on Linux.

**Parent link.** The core's stdin is a pipe held by the app, as on Linux. Windows watches it by polling
(`PeekNamedPipe`), never with a waiting read: a synchronous read left pending holds the pipe's file object and blocks
every other call on it, including the C runtime start-up of any DLL loaded meanwhile. A closed write end is the
end-of-file.

## Methods (minor 1 and 2)

| Method | Params | Result |
|---|---|---|
| `status.get` | `{}` | `{phase, core_instance_id, version, capabilities}`. Phase is one of `starting`, `ready`, `degraded`, `quiescing`. |
| `events.subscribe` | `{after: cursor or null}` | `{event_high, reset_required}`. If `after` is unknown or expired, `reset_required` is true: see **Reset** under the delivery rules. |
| `conversations.list` | `{}` | `{items, watermark}`. Each item is `{id, title, rev, parent_id, inherited_from, updated_at, unread, archived, temporary?, activity}`, where `activity` is `{running: {request_id, generation} or null, queued: [{request_id, generation}]}` and `inherited_from` is null, or for a child `{conversation_id, message_id, title}`: the parent, the message its context was copied through, and the parent's title when the child was made. The list is complete through `watermark`, under the same snapshot rules as below. |
| `conversations.create` | `{title?, parent_id?, temporary?}` | `{conversation}`. A `parent_id` makes a child seeded from the parent's current context. |
| `conversations.update` | `{id, expected_rev, title?, archived?, temporary?: false}` | `{conversation}`, or the error `stale_binding` if `expected_rev` doesn't match |
| `messages.list` | `{conversation_id, before?, limit}` | `{items, has_more, watermark, activity?, tools?}`. Committed messages only, newest last. `limit` is at most 100. Used for older pages; the current state comes from `conversation.snapshot`. |
| `conversation.snapshot` | `{conversation_id, limit?}` | The conversation's authoritative state at `watermark`: see **Snapshots** below. |
| `submission.send` | `{client_submission_id, conversation_id, text}` | `{disposition, request_id?, message_id?}`, where disposition is `accepted` or `rejected`. Sending the same `client_submission_id` again returns the original answer and never admits a second request. |
| `control.stop` | `{control_command_id, conversation_id, request_id, generation}` | `{disposition}`: `requested`, `not_running` or `stale_binding`. Settlement arrives as events. A running request takes a stop from the moment it starts, while its attachments are prepared too (1.11.0); stopped before its turn starts, it sends nothing to the model, not even a history summary. |
| `control.steer` | `{control_command_id, conversation_id, request_id, generation, text}` | `{disposition, sequence?}`: `queued`, `closed` or `stale_binding` |
| `runtime.shutdown` | `{reason}` | `{disposition: "accepted"}`. The core then stops admitting work, settles or cancels it, persists, and exits. Pending or unknown work is reported as events, and again at the next start. |

Attachments, artifacts, settings, schedules and the rest of the management surface arrive in later minors.

### Snapshots

`conversation.snapshot` returns everything a conversation view shows, so the app can rebuild it exactly after a
reconnect, a reset or a window reload, without relying on events it may have missed:

| Field | Contents |
|---|---|
| `watermark` | The profile cursor through which the snapshot is complete |
| `conversation` | The conversation record |
| `messages` | `{items, has_more}`: the latest committed messages (at most `limit`, default 100), newest last |
| `running` | `{request_id, generation, started_at}` or `null`. The only valid Stop and Steer target. |
| `queued` | `[{request_id, generation, message_id}]`, oldest first. Follow-ups waiting behind `running`. |
| `recent` | The latest terminal outcomes, newest last, at most 20: `[{request_id, generation, outcome, unknown_effects, at}]`. `outcome` is `completed`, `failed`, `cancelled`, `interrupted` or `suspended`. |
| `unresolved` | Every terminal outcome in the conversation whose unknown effects are not reconciled yet, oldest first, in the same shape as `recent`. Never trimmed and never cleared by later outcomes: a later success is not a reconciliation. An entry leaves only through `effects.resolved`. |
| `tools` | `{<request_id>: [{invocation_id, event_seq?, tool, target?, summary, outcome?, exit_code?, duration_ms?}]}` for the running request and the requests behind the listed messages. `event_seq` is the start, not the settlement. |
| `activity?` | `{positions: {<message_id>: event_seq}, steers: [{request_id, generation, control_command_id, text, event_seq, created_at, disposition}]}` for the same requests. Only accepted, bounded, scrubbed steering input, ordered by admission, never re-submitted or included again in model context. Older events without text stay unprojected. |
| `controls` | `[{control_command_id, kind, request_id, generation, disposition, sequence?}]`: every Stop and Steer bound to the running or queued requests, with its latest disposition. It replaces the app's projection of those controls. |

## Methods (minor 3): the v1 interface surface

Minor 3 adds what the app's v1 interface needs ([`chat-experience.md`](chat-experience.md), v1 column). Everything
Odin can do today stays reachable (D2, D17). The app is a display and control surface for the same engine, never a
second policy layer.

### Conventions

- **Names** are `<domain>.<verb>`. A method that changes nothing (listing, getting, searching, reading, paging,
  validating, checking status) is a read and is answered fresh. Every other method is a command and follows **Command
  identity** (durable receipt, `id_conflict`, `receipt_expired`), including `skills.test` and `codex.login.poll`,
  which can have effects. Upload chunks are the one exception: `attachments.chunk` is idempotent by offset and keeps
  no durable receipt.
- **"Odin shape"** means the same request and result fields as the named route of Odin v4.13.0's web API. The core
  adapts those handlers rather than inventing a parallel model, so the app and Odin stay at parity. A field that only
  made sense for Discord or for multiple users is omitted.
- **Revisions.** A mutation of a revisioned record takes `expected_rev`. A mismatch is `stale_binding`, and nothing is
  applied.
- **Secrets are write-only.** No result, event or log ever carries a secret value. Reads show `{set: true|false}`.
- **Bytes move in bounded chunks** of at most `limits.chunk_bytes` (from `status.get`), base64-encoded, so a frame
  never exceeds `max_frame`.
- **Paths never come from the window.** File content reaches the core only through the upload methods below. The app's
  main process reads only files the user picked or dropped.

### Conversations

| Method | Params | Result |
|---|---|---|
| `conversations.create` | `{title?, parent_id?, from_message_id?, temporary?}` | `{conversation}`. With `parent_id`, a child seeded from the parent's context through `from_message_id` (default: its latest message). The child's `inherited_from` records that origin and cutoff, and never changes. |
| `conversations.delete` | `{id, expected_rev, temporary_only?: true}` | `{disposition: "deleted"}`. While a request in it is running or queued, the error `busy` (`not_dispatched`): nothing changed. Stop the work, then delete again as a new command with a new ID. The visible transcript and its artifacts go; admitted-ID tombstones stay. |
| `conversations.reset_context` | `{id, expected_rev}` | `{conversation}`. Odin's model context restarts; the visible transcript stays. A `notice` message records it. |
| `conversations.mark_read` | `{id, through_message_id}` | `{conversation}` with its new `unread` |

Temporary conversations are excluded from `search.query` and model `search_history` before pagination
or ranking. They remain readable from Trash and as the current conversation. Keeping one makes it
searchable again. Temporary status is a retention policy, not private or stateless mode.

`temporary` is a durable boolean on the conversation record, including snapshots and events. Only explicit
`true` on creation opts in. Missing or `false` means normal; a child never inherits the flag. Keep chat sends
`temporary: false` on update. An update with `true` is `bad_request`. Temporary does not mean memory-only,
and the core does not schedule deletion. For automatic cleanup send `temporary_only: true` on delete: in the
same transaction as the revision check the core refuses non-temporary chats (`stale_binding`) and unresolved
or suspended work (`busy`, `not_dispatched`), including suspensions older than `recent`. Omit this flag for
manual deletion. Neither flag accepts strings, numbers or null.

New `Chat` and `New chat` conversations can get a short local title from their first committed user message,
in the same revision and `conversation.updated` event. A manual title update disables this even if the new
title is a default. Empty, command-like or sensitive-looking input is skipped, without retry on later messages.
Existing conversations are not retitled retroactively.

### Search and jump

| Method | Params | Result |
|---|---|---|
| `search.query` | `{query, conversation_id?, limit (max 50), cursor?}` | `{hits: [{conversation_id, message_id, role, snippet, created_at}], next_cursor?, watermark}`. The visible transcript and artifact names, deletion-aware. A malformed query is `bad_request`, never an empty result. |
| `messages.around` | `{conversation_id, message_id, before (max 50), after (max 50)}` | `{items, has_before, has_after, activity?, tools?}`, newest last |

### Attachments

| Method | Params | Result |
|---|---|---|
| `attachments.begin` | `{client_attachment_id, conversation_id, name, size, mime}` | `{upload_id, chunk_bytes, expires_at}`, or `too_large` / `unsupported_type` before any byte moves |
| `attachments.chunk` | `{upload_id, offset, data_b64}` | `{received}` (total bytes so far). Chunks arrive in order; a repeated `offset` is idempotent. |
| `attachments.commit` | `{upload_id, sha256}` | `{attachment: {ref, name, mime, size, preview_ref?}}`. A digest mismatch is `bad_request`, and nothing is kept. |
| `attachments.cancel` | `{upload_id}` | `{disposition: "cancelled"}`. Also discards a committed upload no message has taken (the app sends it when an attachment is removed before Send); one a message took is `busy`. |

An upload no message takes expires at its `expires_at` (24 hours); the core deletes such uploads when it starts and
every hour. One a message took is kept with its conversation until the conversation is deleted.

`submission.send` gains `attachments: [{ref, add_to_knowledge}]`, and its `text` may be empty when attachments are
present (as on Discord). A bare resume command (`resume` or `continue`) with attachments while stopped work is
preserved is refused (`bad_request`, 1.11.0): a resume continues that work as it was and takes no new content. The
refusal is recorded under its `client_submission_id`, so sending the same submission again returns the same refusal
(and a different submission under that ID is `id_conflict`), even after the work was resumed. Ingesting into knowledge happens only when the user chose it for that attachment; it is never
automatic. The committed user message lists them as
`attachments: [{ref, name, mime, size}]`.

### Results: artifacts and reports

Messages gain `artifacts: [{ref, name, mime, size, kind, available}]`, where `kind` is `image`, `file` or `report`.

| Method | Params | Result |
|---|---|---|
| `artifacts.read` | `{ref, offset, length (max chunk_bytes)}` | `{data_b64, size, eof}`, or `not_found` once deleted or expired |
| `reports.page` | `{report_id, page}` | `{page, pages, text}`. Paging reads the stored result and never re-runs the check. Re-running is the separate command `schedules.run`. |

The app never executes artifact content (no HTML or SVG rendering); it shows images and offers files to open or save.

### Tool details

| Method | Params | Result |
|---|---|---|
| `tool.detail` | `{request_id, invocation_id}` | `{tool, target?, arguments, pending?, previews: [{label, text, truncated}], output: {cursor?, expires_at?}}`. Arguments are scrubbed; previews are labeled as previews. While running, `pending: true` means transient inputs only, with `previews: []` and `output: {}`. Read again after settlement for the saved result. |
| `tool.output` | `{cursor, limit}` | `{text, attachments, next_cursor?, eof, expires_at}`. Retained output, fetched without re-running anything (Odin's `get_tool_output` contract). `text` is the scrubbed text output, and `limit` is in characters, at most 65,536. Binary output is never decoded as text: `attachments` lists each retained binary as `{ref, kind, mime, size, sha256}`, and its bytes are read with `artifacts.read` by offset, so the type, digest, byte offsets and continuation survive. Once the output is no longer kept, the error is `expired`. |

### Running work and resume

| Method | Params | Result |
|---|---|---|
| `work.list` | `{kind?, conversation_id?}` | `{items: [{kind, id, title, state, conversation_id?, request_id?, started_at?, detail, actions}]}`. `kind` is `agent`, `task`, `loop`, `process`, `schedule` or `workflow`. `actions` lists the controls Odin offers for that item now, so the app never guesses them. |
| `work.control` | `{control_command_id, kind, id, action}` | `{disposition}`. `action` is one of the item's `actions`: `stop`, `cancel`, `restart`, `pause`, `resume`, `run_now`, `steer` (an agent, with `text`) or `dismiss` (only an item that ended with an outcome nothing can establish any more, such as an interrupted one: removes its card, `done`; the run's history and the audit log keep what happened). `disposition` is `requested` (settled later as `work.updated`), `done`, or `not_available` when the item no longer offers that action. |
| `control.resume` | `{control_command_id, conversation_id, request_id, generation}` | `{disposition: "admitted" or "rejected", reason?}`. Guarded resume binds the exact preserved request: one whose latest outcome is `interrupted` or `suspended`. Unknown effects reject it, and so does other work running in the conversation. Admitted work starts again as that request with a new `generation`. |
| `effects.acknowledge` | `{control_command_id, conversation_id, request_id, generation}` | `{disposition: "acknowledged", "already_acknowledged" or "not_found", remaining: 0}`. The owner dismisses the unknown-outcome notice of an ended request. Presentation only: the operation ledger keeps the effects unknown, nothing is replayed, and resume still refuses the request. The first acknowledgement appends `effects.resolved` `{conversation_id, request_id, generation, remaining: 0}`, and later snapshots leave the request out of `unresolved` (it stays in `recent` with its count). |

### Status, usage and reload

| Method | Params | Result |
|---|---|---|
| `status.get` | `{}` | Minor 1's fields plus `model: {main, effort, provider}`, `providers: [{name, health}]`, `limits: {chunk_bytes, attachment_bytes, attachments_per_turn}` and `summary`, the text Odin's `/status` shows. `first_run` is the core's own account of provider setup: `{state, reason, keyring_unavailable}`, plus, once credentials could be read, `provider` (the provider setup is for: `codex`, `compat` or `ollama`) and `credential_present` (whether a Codex account or compatible API key is stored; null for Ollama, which needs none). |
| `usage.get` | `{period}`: Odin's `/usage` ranges, `24h`, `7d`, `30d` or `all`; `7d` when omitted, as in Odin | `{period, tokens, input_tokens?, output_tokens?, context: {used, budget}, quota: [{account, window, used_percent, resets_at}], summary}`. Every number is `{value, kind}`: `kind` is `measured`, `estimated` or `unknown`, and `value` is null when unknown, never an invented number. `quota` lists the account in use first. `summary` is the text Odin's `/usage` shows. |
| `runtime.reload` | `{scope}` (`skills`, `config` or `context`) | `{disposition, summary}`. With `context`, it is Odin's `/reload`: reload the context files and show what is in context. |

Token counts cover the profile over `period`, not just the selected chat or quota account.
Older cores omit the breakdown. When present, each direction has its own measurement kind;
the total is unknown if either direction is unknown, otherwise estimated if either is estimated.
These counts do not measure context occupancy. Only show a context percentage when both
the used count and a positive budget are available from the context snapshot.

### Notifications

The core emits `notification.intent` events; the app decides how to show them from its own settings (previews on by
default, D13; mute; quiet hours). `notifications.ack` `{dedupe_key, outcome}` (`shown`, `suppressed` or `failed`)
records what happened. An outcome of `shown` means the OS accepted it, not that anyone saw it.

### Settings and secrets

| Method | Params | Result |
|---|---|---|
| `settings.schema` | `{}` | Odin's `GET /api/config/meta`: `{schema_version, revision, fields, status}`. Each field keeps Odin's apply-registry record: `path`, `label`, `description`, `type`, `enum`, `constraints`, `default`, `nullable`, `sensitivity`, `apply_mode` (`live_read`, `live_apply`, `live_for_new_work`, `restart`, `activation_required` or `dormant`), `apply_handler`, `restart_reason`, `activation_policy`, `consumers`, `save_effect`, `runtime_effect`, `desired`, `effective`, `pending_restart` and `apply_state` (`applied`, `pending_restart`, `dormant`, `invalid`, `drift` or `unknown`). Saved and effective values stay distinct, and a sensitive field's values are redacted. Where Odin's `apply_handler` is a dedicated route, the core names the desktop method that does the same (see Dedicated settings methods). The result also carries Odin's image-model intent: `image_models` `{image_model, outer_model}`, each `{effective, default, status}`, where `status` is `follow` (no saved value, so it moves with the shipped default) or `pin` (saved), and `image_models_revision`. |
| `settings.set` | `{expected_revision, changes: [{path, value} or {path, delete: true}]}` | Odin's `PUT /api/config` semantics: partial, validated as a whole, persisted before the runtime changes. The result is `{revision, fields}`: the changed fields' records, saying what saving did and what the running core does now. A field whose `apply_handler` is a dedicated method is refused here, naming that method. A stale `expected_revision` is refused as `stale_binding`. Validation errors name the field. Either way, nothing is applied. |
| `secrets.set` | `{path, value}` | `{set: true}`. The value is stored in the profile's keyring and never echoed. |
| `secrets.clear` | `{path}` | `{set: false}` |

#### Dedicated settings methods

A field record's `apply_handler` names the method that changes it. There are two kinds, and the method name says which.

- **Settings-shaped methods** take exactly `settings.set`'s params, `{expected_revision, changes}`, and answer its result, `{revision, fields}`. Each accepts only the fields whose `apply_handler` names it, and refuses any other field, naming the right method. It runs its owner's transaction instead of the generic one: validate, save, then apply to the running owner. If applying fails, the previous saved values are restored and the error is the answer, so saved and running values never part silently. A secret field of the same owner is set with `secrets.set`, which applies it through the same transaction.
- **Section methods** have their own params, listed under Management domains. The settings form shows their fields read-only, pointing at the section's own controls.

| Settings-shaped method | Odin route | Fields |
|---|---|---|
| `providers.codex.set` | `PUT /api/llm/codex/config`; the request and retry fields apply as `POST /api/codex/reload` does | `openai_codex.*`, except `openai_codex.auxiliary.*` |
| `providers.auxiliary.set` | `PUT /api/llm/auxiliary/config` | `openai_codex.auxiliary.*` |
| `providers.ollama.set` | `PUT /api/llm/ollama/config` | `ollama.*` |
| `providers.compat.set` | `PUT /api/openai-compatible/config` | `openai_compatible.*` |
| `computer.activation.set` | `POST /api/computer/enabled` | `computer.enabled`: on is activation, off is revocation |

| Section method | Fields |
|---|---|
| `models.main.set` | `llm_provider.*` |
| `models.agents.set` | `agents.model`, `agents.auto_model_allowlist`, `agents.thinking_mode`, `agents.model_selection_hints` |
| `tools.set_enabled` | `tools.disabled_tools` |
| `tools.timeouts.set` | `tools.tool_timeouts` |
| `hosts.settings`, and the other `hosts.*` methods | `tools.default_host`, `tools.allow_host_tofu`, `tools.hosts` |
| `mcp.save`, `mcp.set_global_enabled`, `mcp.set_limits` | `mcp.*` |
| `webhooks.outbound.*` | `outbound_webhooks.*` |

A field Odin saves with its generic route, such as `personality.user_presets`, names `settings.set`, and the core does what Odin's route does after saving it (here, republishing the presets).

**Image-model intent.** `models.image.intent` `{expected_revision, operations}` is Odin's `POST /api/config/image-models`. `operations` maps `image_model` and/or `outer_model` to `follow` or `pin`. `follow` removes the saved value, so the leaf follows the shipped default from then on; `pin` saves the value in effect now, even when it equals the default. A plain `settings.set` of one of these leaves keeps Odin's rule: a value equal to the default keeps following. `expected_revision` is the last `image_models_revision`; a stale one is refused as `stale_binding`, and nothing changes. The answer is `{image_models, image_models_revision, revision}`: the intent changes the saved settings, so `revision` moves too.

### Management domains

Each method has the Odin shape of the listed route.

| Domain | Methods | Odin shape |
|---|---|---|
| Codex accounts | `codex.accounts.list`, `codex.accounts.activate`, `codex.accounts.remove`, `codex.accounts.label`, `codex.login.begin`, `codex.login.poll` | `GET /api/codex/status`, `POST /api/codex/account/{index}/activate`, `DELETE /api/codex/account/{index}`, `PUT /api/codex/account/{index}/label`, `POST /api/codex/device-code`, `POST /api/codex/device-poll`. One difference: `codex.login.poll` checks once and answers `{status: "pending"}` or `{status: "authenticated", email, account_id}`, and the app polls at the code's `interval`. Odin's route waits up to 15 minutes in one request; a request that long can't survive a reconnect. A code past its lifetime is `expired`. |
| Models | `models.main.set`, `models.agents.get`, `models.agents.set`, `models.discover`, `models.image.intent`, `models.status` | `PUT /api/llm/main-model`, `GET` / `PUT /api/agents/model`, `POST /api/config/image-models` (see Image-model intent). `models.status` is `GET /api/llm/status`; each `model_catalogue` row also carries `builtin_hint`, the description Odin gives automatic agent selection for that model (empty when it ships none), and the result carries `agent_default_candidates`, the models automatic selection uses while `agents.auto_model_allowlist` is empty. `models.discover` `{provider, base_url?}` lists the models an endpoint offers, including one configured but not enabled yet: `POST /api/ollama/probe-models` for `ollama`, `GET /api/openai-compatible/models` for `compat`. Odin's compatible route answers 503 until its client exists, so the core asks the endpoint itself, with the given or saved `base_url` and the stored key, and never needs the provider enabled first. |
| Personality | `personality.get`, `personality.set`, `personality.presets.save`, `personality.presets.delete` | `/api/personality`, `/api/personality/presets`. `personality.get` answers `{preset, custom_name, custom_identity, custom_voice, presets: {key: {name, identity, voice}}, builtin_presets, user_presets}`. `personality.set` `{preset, custom_name?, custom_identity?, custom_voice?}`, where `preset` `custom` uses the custom fields. `personality.presets.save` `{name, display_name?, identity?, voice?}` (a name of lowercase letters, digits, `_` and `-`; built-ins can't be overwritten; identity or voice is required). `personality.presets.delete` `{name}` refuses a built-in. |
| Tools | `tools.list`, `tools.set_enabled`, `tools.timeouts.get`, `tools.timeouts.set` | `GET /api/tools/builtins`, `POST /api/tools/builtins/{name}/enabled` (`{name, enabled}`; answers with the inventory), `/api/tools/timeouts` (`{default_timeout, overrides}`) |
| Skills | `skills.list`, `skills.get`, `skills.save`, `skills.validate`, `skills.test`, `skills.set_enabled`, `skills.delete`, `skills.config.get`, `skills.config.set` | `/api/skills` and its sub-routes. `skills.save` `{name, code, create}` is `POST /api/skills` when `create` is true and `PUT /api/skills/{name}` otherwise. `skills.test` `{name}` runs the skill with empty input, as Odin's route does. |
| MCP servers | `mcp.list`, `mcp.status`, `mcp.save`, `mcp.set_enabled`, `mcp.delete`, `mcp.reconnect`, `mcp.refresh_tools`, `mcp.tools`, `mcp.set_global_enabled`, `mcp.set_limits` | `/api/mcp/*`. `mcp.save` `{name, expected_revision?, …}` creates the server when `name` is new and updates it otherwise (Odin's `POST /api/mcp/servers` and `PUT /api/mcp/servers/{name}` in one method; there is no `create` flag, and any field outside these is refused), with Odin's body: plain fields, plus `headers_set`/`headers_remove` and `env_set`/`env_remove` for values that are never read back. A field left out keeps its current value. `mcp.set_enabled` `{name, enabled}` answers the whole status, as Odin's route does. `mcp.set_global_enabled` `{enabled}` is `POST /api/mcp/enabled` and answers only `{saved, enabled, connected_count}`; `mcp.set_limits` `{max_published_tools_per_server?, max_published_tools_global?}` is `POST /api/mcp/limits` and answers `{saved, …status}`. In `mcp.save`, `args: []` clears the arguments and `tool_allowlist: null` offers every tool again; a field left out keeps its value. |
| Outbound webhooks | `webhooks.outbound.list`, `webhooks.outbound.save`, `webhooks.outbound.delete`, `webhooks.outbound.test` | `/api/outbound-webhooks*`. `webhooks.outbound.save` without `id` is `POST`, and with `id` is `PUT /api/outbound-webhooks/{id}`, with Odin's fields: `name`, `url`, `secret`, `events`, `enabled`, `scrub_secrets`, `verify_ssl`. The secret is write-only: answers say only whether one is set. `webhooks.outbound.test` `{id}` sends Odin's test delivery. |
| Hosts and trust | `hosts.list`, `hosts.settings`, `hosts.prepare`, `hosts.test`, `hosts.commit`, `hosts.set_enabled`, `hosts.references`, `hosts.delete`, `hosts.public_key`, `hosts.force_revoke` | `/api/hosts`, `POST /api/hosts/settings` (`default_host`, `allow_host_tofu`), `/api/hosts/candidates` with `/candidates/{token}/test` and `/commit`, `/{alias}/enabled`, `/{alias}/references`, `DELETE /api/hosts/{alias}`, `/api/hosts/public-key`, `POST /api/hosts/{alias}/force-revoke` (immediate revocation of leased host generations). `hosts.prepare` takes Odin's body: `alias`, `address`, `ssh_user`, `port`, `os`, `description`, `trust_mode` and `expected_fingerprints` for pinned or CA trust. Trust on first use is Odin's two steps: a prepare without `candidate_fingerprints` returns the scanned fingerprints, and a second prepare sends them back with `confirm_tofu`. A local address, exactly `127.0.0.1`, `localhost` or `::1` as Odin has it, needs `confirm_local`; Odin then trusts it as `legacy` with no fingerprints, whatever trust was asked for, and lists it with `trust_state: local`. `hosts.test` and `hosts.commit` take `{token}`. |
| Schedules | `schedules.list`, `schedules.save`, `schedules.delete`, `schedules.run`, `schedules.reset_failures`, `schedules.history`, `schedules.validate_cron` | `/api/schedules/*`. `schedules.save` without `id` is `POST /api/schedules`, and with `id` is `PUT /api/schedules/{id}` (including `paused`), with Odin's fields: `description`, `action` (`reminder`, `check`, `workflow` or `webhook`; set when the schedule is created, and refused on a change), `cron` or `run_at` (an explicit instant with its offset, in the future), `cron_timezone`, `message`, `tool_name`, `tool_input`, `report_format`, `steps`, `webhook_config`, `max_retries`, `retry_backoff_seconds`. A change sends only what changed, and new timing replaces the old. A schedule's `channel_id` is the conversation it reports to. A one-time schedule whose time passes while it is paused goes inert (`inert_reason`), and a new `run_at` re-arms it. `schedules.run` `{id}` answers Odin's `{status, schedule_id, error?, warning?}` (`success`, `failure` or `skipped`). `schedules.history` `{id?, limit?}` answers Odin's entries `{timestamp, schedule_id, description, action, status, duration_ms, error?, retry_attempt?}`. `schedules.validate_cron` `{expression}` answers `{valid, next_runs}`. |
| Memory | `memory.list`, `memory.get`, `memory.set`, `memory.delete`, `memory.bulk_delete` | `/api/memory/*`. `memory.list` answers `{scope: {keys, count}}` for each scope (`global`, and the owner's own); `memory.get` `{scope, key?}` answers `{scope, entries}` or `{scope, key, value}`; `memory.set` `{scope, key, value}`; `memory.delete` `{scope, key}`; `memory.bulk_delete` `{entries: [{scope, key}]}` answers `{status, count}`. Memory is injected in full into every request, as in Odin. |
| Named lists | `lists.list` `{}` → `{items: [{name, count, updated_at}]}`; `lists.get` `{name}` → `{name, items}`; `lists.delete` `{name}` | No Odin route: the core reads and writes the same store as Odin's `manage_list` tool |
| Knowledge | `knowledge.list`, `knowledge.search`, `knowledge.ingest`, `knowledge.reingest`, `knowledge.delete`, `knowledge.versions`, `knowledge.restore` | `/api/knowledge/*`. `knowledge.list` answers sources `{source, chunks, uploader, ingested_at, content_hash, preview?}`. `knowledge.search` `{q, limit?}` answers chunks `{chunk_id, content, source, score, chunk_index}`. `knowledge.ingest` `{source, content}` answers `{source, chunks?, status, outcome, duplicate_of?, message?}`, where `outcome` is `created`, `unchanged`, `duplicate` (identical content stored elsewhere; nothing new) or `conflict` (near-duplicate; not stored). `knowledge.reingest` `{source}`, `knowledge.delete` `{source}` (`{status, chunks_removed}`), `knowledge.versions` `{source}` (`[{id, version, content_hash, chunk_count, uploader, action, created_at, diff_summary}]`), `knowledge.restore` `{source, version}` (`{status, source, version, chunks}`). |
| Records | `audit.query`, `audit.verify`, `usage.get`, `health.get`, `logs.search`, `turn_state.list`, `computer.status`, `computer.reconcile` | `/api/audit*`, `/api/usage*`, `/api/health/components`, `/api/logs/search`, `/api/turn-state/*`, `/api/computer/*`. `audit.query` `{tool?, host?, q?, date?, error_only?, limit?}` answers entries `{timestamp, tool_name, tool_input, approved, result_summary, execution_time_ms, error, …}` with inputs scrubbed. `audit.verify` answers `{valid, total, verified, first_bad?, reason?, …}`. `health.get` answers `{overall, components: [{name, healthy, status, detail}], healthy_count, degraded_count, down_count, unconfigured_count, total, checked_at}`. `logs.search` `{q?, level?, tool?, start?, end?, limit?}` answers `{entries, count}`. `turn_state.list` `{limit?}` answers Odin's envelope `{schema_version, availability, observed_at, data}`, with the preserved and attention-needing requests in `data.turns`. `computer.status` answers Odin's one lifecycle `{available, state, session_id, generation, session_generation, enabled, last_action, last_verification, error?, recovery: {status, reason, complete, …}}`. `computer.reconcile` `{session_id, generation, acknowledgment}` binds `session_generation` and needs the acknowledgment `ACKNOWLEDGE UNVERIFIED CLEANUP <session_id>`, as in Odin; it answers the same status. Success says only that Odin acted: `recovery.status` says what, `operator_acknowledged_unverified` (closed on the operator's word, cleanup unverified), `unknown` with its reason (still quarantined) or `absence_verified`, and `complete` is never implied. |

### New events and errors

| Event | Payload |
|---|---|
| `conversation.deleted` | `{conversation_id}` |
| `conversation.context_reset` | `{conversation_id, message_id}` (the recording notice) |
| `artifact.unavailable` | `{conversation_id, message_id, ref, reason}` |
| `work.updated` | `{kind, id, state, conversation_id?}` |
| `notification.intent` | `{conversation_id, message_id, category, preview, dedupe_key}`. `preview` is scrubbed. |
| `settings.changed` | `{rev, paths, restart_required}` |

| Error | Meaning |
|---|---|
| `too_large` | Over a size limit. The limit is in `status.get` `limits`. |
| `unsupported_type` | The core does not accept this type for this use |
| `expired` | An upload, cursor or login code passed its expiry |

## Events

| `type` | Payload |
|---|---|
| `runtime.status` | `{phase, …}` |
| `conversation.created`, `conversation.updated` | `{conversation}` |
| `message.committed` | `{conversation_id, message: {id, role, text, created_at, request_id?, client_submission_id?}}`. `role` is one of `user`, `assistant`, `notice`, `update`. For `assistant`, `text` is the guarded, committed reply. An `update` is a live-update note of `request_id` (1.12.0): no notification, never unread. A `user` message carries the `client_submission_id` it was admitted under, so the app reconciles exactly. |
| `request.queued`, `request.started` | `{conversation_id, request_id, generation}` |
| `request.completed`, `request.failed`, `request.cancelled`, `request.interrupted`, `request.suspended` | `{conversation_id, request_id, generation, unknown_effects}` |
| `tool.started` | `{conversation_id, request_id, invocation_id, tool, target?, summary}` (scrubbed) |
| `tool.settled` | `{conversation_id, request_id, invocation_id, outcome, exit_code?, duration_ms, evidence_ref?}`. `outcome` is one of `success`, `failure`, `unknown`. |
| `control.receipt` | `{conversation_id, request_id, generation, control_command_id, kind, disposition, text?}`. `kind` is `stop` or `steer`. `disposition` is one of `requested`, `confirmed`, `queued`, `consumed`, `closed`, `stale_binding`. Only the queued steer includes its scrubbed `text`. |
| `effects.resolved` | `{conversation_id, request_id, generation, remaining}`. Unknown effects of that request were reconciled; when `remaining` is 0 it leaves `unresolved`. Since 1.0.2 the owner's `effects.acknowledge` sends it with `remaining: 0`: a dismissal of the notice, not a resolution of the effects. |

**No event ever carries reply text that the guards have not accepted** (D9).

## Delivery rules

- **Ordering.** `seq` is monotonic across the whole profile. `cursor` is opaque; in v0 it is the decimal `seq`. Gaps are
  normal, so the app never assumes events are contiguous.
- **Duplicates.** Events reach the app at least once, so the app deduplicates by `seq`.
- **Reconnect.** The app sends `hello`, then `events.subscribe` with `after` set to the last cursor it received.
- **Snapshot and tail.** A snapshot is complete through its `watermark`: every event with `seq` at or below it is
  already reflected. The app applies a snapshot, then only events above its watermark. While a snapshot is in flight,
  the app holds that conversation's events and replays the ones above the watermark when it arrives. A snapshot older
  than state the app has already applied is discarded, and so is the answer to a superseded snapshot request.
- **Reset.** `reset_required` means the interval since the app's cursor is unknown, never empty. The app's event
  cursor moves to `event_high`, every conversation projection is discarded, the conversation list is reloaded, and
  each open view fetches a fresh snapshot. Nothing from the old projections survives a reset.
- **Subscriptions are stream control, not commands.** The answer to `events.subscribe` is applied whenever it arrives,
  even after the request timed out, and before any event that follows it. A subscription is never re-sent as an
  unreceipted command: each connection makes exactly one new one.
- **Acting on a view.** The app sends a message, Steer or Stop for a conversation only while that conversation's
  projection is authoritative (its snapshot has arrived). While it loads, drafts are kept and nothing is routed.
- **A lost receipt.** If a `req` gets no `res` (a timeout or disconnect), the app re-sends the **same `id`** after
  reconnecting. It never invents a new one. The core answers a known `id` with its original result. Until then the
  outcome is unknown, which the app shows as "waiting for confirmation", never as a failure.
- **Core restart.** A new `core.instance_id` means a new incarnation. The app handshakes again and catches up from its
  cursor. Work interrupted by the crash is reported by the core as `request.interrupted`, never replayed.

## Command identity

- **Binding.** A command ID (`req.id`) is bound to the profile, the method and the canonical params (JSON with sorted
  keys). The same ID with the same method and params returns the original result. The same ID with a different method
  or params is refused with `id_conflict` and runs nothing.
- **Refusals are answers.** A refusal (`busy`, `stale_binding`, a validation error) is that command's final answer,
  and the same ID returns it again. Re-sending the same ID is for an outcome the app never received. After the cause of
  a refusal clears, trying again is a new command with a new ID.
- **Durability.** Receipts for commands that admit or change something (`submission.send`, `control.*`,
  `conversations.create`, `conversations.update`, `runtime.shutdown`) are durable and survive core restarts. Read
  methods (`status.get`, `*.list`, `conversation.snapshot`, `events.subscribe`) are not cached.
- **Expiry.** When a receipt's body is pruned, a tombstone of its binding stays for the profile's lifetime. Re-sending
  that ID returns `receipt_expired` with disposition `outcome_unknown`. An expired ID is never admitted as new.
- **The development fixture** keeps receipts in memory only, so it doesn't meet the durability rule across its own
  restarts. The real core (Phase 2) must.

## Errors

| `code` | Meaning |
|---|---|
| `bad_request` | Malformed or out-of-bounds parameters |
| `unauthorized` | The handshake hasn't completed, or the credential doesn't match |
| `incompatible` | The protocol or a required feature isn't supported |
| `not_found` | The entity doesn't exist |
| `stale_binding` | The expected revision, request or generation doesn't match. The command is refused and never retargeted. |
| `capability_unavailable` | The feature isn't available or qualified |
| `storage_unavailable` | Durable admission couldn't be established |
| `busy` | Refused for now, and nothing happened. After the cause clears, try again as a new command with a new `id`; the same `id` returns this answer again. |
| `id_conflict` | The command ID is already bound to a different method or params. Nothing ran. |
| `receipt_expired` | The ID was used before and its receipt was pruned. Its outcome is unknown; it is never re-admitted. |
| `internal` | A bounded, scrubbed description of a core fault |

`disposition` uses the core-contracts vocabulary: `rejected`, `not_dispatched`, `accepted`, `outcome_unknown` and so on.

## Versions

Major `0` is pre-release, and any change may break compatibility. From `1.0`, a major mismatch is `incompatible`. Minor
features are negotiated through `features`.
