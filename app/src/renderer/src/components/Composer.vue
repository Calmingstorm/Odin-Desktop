<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { observeComposer } from '../composer-geometry'
import { enterMode, modifiedMode } from '../composer-shortcuts'
import { dispatch, matchCommands, parseCommand } from '../commands'
import { canAct, chatUnavailable, enterCreatedChat, homeReady, loadFailure, prepareFirstMessage, retry, send, showSetupReminder, state, stop, type ComposerMode } from '../store'
import { codexSignInNeeded, setupMissing } from '../provider-setup'
import { refreshStatus } from '../stores/status'
import { useStoppingLabel } from '../stopping-label'
import { unavailableText } from '../capability'
import { reportParts } from '../../../shared/report-text'
import { status } from '../stores/status'
import { assistantName } from '../assistant-name'
import {
  addFiles,
  addPasted,
  adoptHomeDraft,
  attachmentsFor,
  box,
  composer,
  draftRevision,
  edit,
  isSending,
  pickFiles,
  removeAttachment,
  retryVoiceNote,
  runBoxCommand,
  sendBox,
  setKnowledge,
  showDraft,
  stageForBox,
  uploadStaged
} from '../stores/composer'
import { MAX_SECONDS, clock, recorder, startRecording, stopRecording } from '../stores/recorder'
import AttachmentTray from './AttachmentTray.vue'
import HeaderModelSwitcher from './HeaderModelSwitcher.vue'
import CommandPalette from './CommandPalette.vue'
import Icon from './Icon.vue'
import { commandKey, shortcutLabel } from '../shortcuts'

// The box's text is its conversation's draft (stores/composer.ts); typing saves it.
const text = computed({ get: () => box.text, set: (value: string) => edit(value) })
const busy = ref(false)
const core = computed(() => state.app.link === 'ready' && status.epoch === state.recoveryEpoch &&
  (!state.app.coreInstanceId || status.core?.core_instance_id === state.app.coreInstanceId) ? status.core : null)
const dragging = ref(false)
const stopButton = ref<HTMLButtonElement | null>(null)
const sendButton = ref<HTMLButtonElement | null>(null)
const messageField = ref<HTMLTextAreaElement | null>(null)
const measurement = ref<HTMLDivElement | null>(null)
let geometry: ReturnType<typeof observeComposer> | undefined
onMounted(() => {
  // Object-renderer component tests have no layout engine; real DOM geometry is tested separately.
  if (messageField.value && measurement.value && typeof getComputedStyle === 'function') {
    geometry = observeComposer(messageField.value, measurement.value)
  }
})
onUnmounted(() => geometry?.dispose())
watch(text, () => geometry?.update(), { flush: 'post' })
const selected = ref(0)
const paletteDismissed = ref(false)
const runningRequest = computed(() => (state.activeId ? (state.views[state.activeId]?.running ?? null) : null))
const running = computed(() => Boolean(runningRequest.value))
const { stopping, label: stoppingLabel } = useStoppingLabel()
// Until the open conversation's snapshot arrives, nothing is routed; the draft can still be edited.
const boxKey = computed(() => state.activeId ?? state.homeDraft?.key ?? null)
let boxGeneration = 0
watch(boxKey, () => { boxGeneration += 1 }, { flush: 'sync' })
onUnmounted(() => { boxGeneration += 1 })
const ready = computed(() => state.activeId ? canAct(state.activeId) : homeReady())
const loadError = computed(() => loadFailure())
const loading = computed(() => state.app.link === 'ready' && Boolean(state.activeId) && !ready.value && !loadError.value)
const attachments = computed(() => attachmentsFor(boxKey.value))
const staging = computed(() => !!boxKey.value && !!composer.staging[boxKey.value])
const hasFiles = computed(() => attachments.value.some((a) => !a.held))
// Keep Stop mounted for the whole turn. A draft slides it left to make room for Send.
const stopOnly = computed(() => running.value && !text.value.trim() && !attachments.value.length && recorder.phase === 'idle')
const stopDisabled = computed(() => stopping.value || !canAct(state.activeId) || isSending(state.activeId))
watch([stopOnly, running], async ([single, active]) => {
  const removed = single ? sendButton.value : !active ? stopButton.value : null
  if (!removed || document.activeElement !== removed) return
  await nextTick()
  if (document.activeElement === document.body) messageField.value?.focus()
})
const uploading = computed(() => attachments.value.some((a) => a.status === 'uploading'))
const failedAttachment = computed(() => attachments.value.some((a) => a.status === 'failed'))
const failedNotes = computed(() => attachments.value.filter((a) => a.voiceNote && a.status === 'failed'))
function retryRecording(id: string): void {
  if (ready.value && boxKey.value) void retryVoiceNote(boxKey.value, id)
}
// The status bar already owns a refused usage report; don't repeat that same message below the box.
const notice = computed(() => state.app.link === 'ready' && status.usageUnavailable && state.notice === status.usageError ? '' : state.notice)
// Local command reports have no chat task terminal event. Announce only
// readiness and the structural title, never report contents or composer drafts.
const reportAnnouncement = computed(() => state.panel ? `${state.panel.title} report ready.` : '')
// A core report shows its bold and code as Odin's Discord replies do; other panels show their text as written.
const panelParts = computed(() =>
  state.panel?.report ? reportParts(state.panel.text) : [{ text: state.panel?.text ?? '', bold: false, code: false }]
)
const paletteOpen = computed(() => !paletteDismissed.value && text.value.startsWith('/') && !text.value.includes('\n'))
// Dismissing suggestions changes only their presentation, not what a completed slash command executes.
// Side questions can be pasted or multiline. Never let the palette's presentation
// rules turn a /btw invocation into an ordinary send (including a first message).
const sideCommand = computed(() => /^\s*\/btw(?:\s|$)/i.test(text.value))
const matches = computed(() => sideCommand.value ? matchCommands('/btw') :
  (text.value.startsWith('/') && !text.value.includes('\n') ? matchCommands(text.value) : []))
const canSend = computed(
  () =>
    ready.value &&
    box.owner === boxKey.value &&
    !staging.value && !state.startingChat &&
    !busy.value &&
    // A send of this conversation's box is still out (perhaps from before the chat was left and reopened).
    !isSending(state.activeId) &&
    // A voice note being recorded isn't in the tray yet: Done adds it, then it can be sent.
    recorder.phase === 'idle' &&
    !uploading.value &&
    !failedAttachment.value &&
    (text.value.trim().length > 0 || hasFiles.value)
)
// A steer is text-only. Files and voice notes always travel with a follow-up.
function sendMode(modified: boolean): ComposerMode {
  if (!running.value || hasFiles.value) return 'queue'
  return modified ? modifiedMode.value : enterMode.value
}
const buttonLabel = computed(() => {
  if (matches.value.length) return 'Run command'
  if (!running.value) return 'Send'
  return sendMode(false) === 'steer' ? 'Steer' : 'Queue'
})
const runningKeys = computed(() => `Enter to ${enterMode.value} · ${shortcutLabel('Enter')} to ${modifiedMode.value}`)
const keyHelp = computed(() => {
  if (sideCommand.value) return 'Enter for Side chats · Attachments stay here'
  if (matches.value.length) return 'Enter to run command'
  if (!running.value) return 'Enter to send'
  if (hasFiles.value) return 'Enter to queue attachments'
  return runningKeys.value
})
const buttonTitle = computed(() => {
  if (matches.value.length || hasFiles.value) return keyHelp.value
  const actions = `${runningKeys.value} · Click to ${enterMode.value} · ${shortcutLabel('click')} to ${modifiedMode.value}`
  return running.value ? actions : `Enter to send\nWhile working: ${actions}`
})
const placeholder = computed(() =>
  chatUnavailable() ? 'Chat unavailable. Use /status or /usage for core reports.' : running.value ? (sendMode(false) === 'steer' ? 'Steer the current task…' : 'Queue a follow-up…') : `Message ${assistantName()}`
)

// Each conversation keeps its own draft. While switching, the box belongs to no conversation until the next draft
// has loaded, so nothing typed or shown can be sent to the wrong one.
watch(
  boxKey,
  (id) => {
    selected.value = 0
    void showDraft(id, () => boxKey.value === id)
  },
  { immediate: true }
)
watch(text, () => {
  paletteDismissed.value = false
  if (selected.value >= matches.value.length) selected.value = 0
})

// Codex chosen with no account stored is the one setup state that certainly can't reach a model: a message sent then
// stays in the box, unsent, and the note says what to do. Other incomplete setups (a local server with no key, say)
// may still work, so they never hold a message back. Slash commands still run.
const setupBlocked = ref(false)
watch(codexSignInNeeded, (needed) => { if (!needed) setupBlocked.value = false })
const setupNote = computed(() => setupMissing.value && (state.setupReminderHidden || setupBlocked.value))
const setupNoteText = computed(() => !codexSignInNeeded.value ? "Provider setup isn't finished."
  : state.setupReminderHidden ? 'Odin needs a ChatGPT sign-in before it can reply. Your message stays here until then.'
    : 'Sign in above to send. Your message is kept.')
// What a send is bound to: its conversation, draft, attachments, mode and, for a steer, the exact running request.
const submission = (modified: boolean): string => JSON.stringify([state.activeId, box.owner, box.text, sendMode(modified),
  runningRequest.value ? [runningRequest.value.request_id, runningRequest.value.generation] : null, attachments.value])
const settingUp = ref(false)
async function showSetup(): Promise<void> {
  if (settingUp.value) return
  settingUp.value = true
  try { await showSetupReminder() } finally { settingUp.value = false }
}
async function submit(modified = false): Promise<void> {
  if (sideCommand.value || matches.value.length) return runCommand()
  if (!canSend.value) return
  busy.value = true
  try {
    if (codexSignInNeeded.value) {
      // Confirm with the core first: a stale reading must never hold a message back. The send belongs to this
      // conversation, its draft, attachments and mode: if any of them changes meanwhile, nothing is sent.
      const binding = submission(modified)
      await refreshStatus()
      if (codexSignInNeeded.value) { setupBlocked.value = true; return }
      if (submission(modified) !== binding) return
    }
    if (!state.activeId && state.homeDraft) {
      const { key, temporary } = state.homeDraft
      const revision = draftRevision(key), epoch = state.recoveryEpoch, draftGeneration = boxGeneration
      const binding = submission(modified)
      const unchanged = () => boxGeneration === draftGeneration && box.owner === key && revision === draftRevision(key) && !staging.value &&
        recorder.phase === 'idle' && submission(modified) === binding
      const id = await prepareFirstMessage(key, unchanged)
      if (!id || !unchanged() || !homeReady() || state.homeDraft?.key !== key || state.recoveryEpoch !== epoch || !canAct(id)) return
      if (!adoptHomeDraft(key, id)) { state.notice = 'Your draft changed. Review it before sending.'; return }
      enterCreatedChat(key, id)
      const rev = draftRevision(id), chatGeneration = boxGeneration
      const files = () => JSON.stringify(attachmentsFor(id).map(a => [a.id, a.addToKnowledge]))
      const originalFiles = files()
      await uploadStaged(id)
      await nextTick()
      if (chatGeneration !== boxGeneration || state.activeId !== id || box.owner !== id || state.view !== 'chat' || state.search.open ||
          !!state.conversations.find(c => c.id === id)?.temporary !== temporary ||
          epoch !== state.recoveryEpoch || !canAct(id) || state.views[id]?.running || draftRevision(id) !== rev ||
          staging.value || recorder.phase !== 'idle' || files() !== originalFiles || failedAttachment.value) return
    }
    await sendBox(state.activeId, (body, refs) => send(body, sendMode(modified), refs))
  } finally { busy.value = false }
}

async function runCommand(): Promise<void> {
  if (busy.value) return
  const command = matches.value[selected.value]
  if (!command) return
  if (command.name === 'btw' && box.owner !== boxKey.value) return
  const { arg } = parseCommand(text.value.trimStart())
  busy.value = true
  try { await runBoxCommand(() => dispatch(command, arg)) } finally { busy.value = false }
}

function onKey(event: KeyboardEvent): void {
  if (event.isComposing) return
  if (paletteOpen.value && event.key === 'Escape') {
    event.preventDefault()
    paletteDismissed.value = true
    return
  }
  if (paletteOpen.value && matches.value.length) {
    const count = matches.value.length
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      selected.value = (selected.value + (event.key === 'ArrowDown' ? 1 : count - 1)) % count
      return
    }
    if (event.key === 'Home' || event.key === 'End') {
      event.preventDefault()
      selected.value = event.key === 'Home' ? 0 : count - 1
      return
    }
    if (event.key === 'Tab' && !event.shiftKey) {
      if (sideCommand.value && parseCommand(text.value).arg) return
      event.preventDefault()
      const command = matches.value[selected.value]
      if (command) {
        text.value = `/${command.name} `
        // Complete once, then let the next Tab leave the field instead of trapping focus.
        void nextTick(() => { paletteDismissed.value = true })
      }
      return
    }
  }
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault()
    if (!event.repeat) void submit(commandKey(event))
  } else if (event.key === '.' && commandKey(event)) {
    event.preventDefault()
    void stop()
  }
}

function pick(index: number): void {
  selected.value = index
  void runCommand()
}

function onDrop(event: DragEvent): void {
  dragging.value = false
  if (chatUnavailable()) return
  const files = Array.from(event.dataTransfer?.files ?? [])
  const id = boxKey.value
  if (files.length && id) void stageForBox(id, () => addFiles(id, files))
}

function onPaste(event: ClipboardEvent): void {
  if (chatUnavailable()) return
  const files = Array.from(event.clipboardData?.files ?? [])
  const id = boxKey.value
  if (!files.length || !id) return // ordinary text paste
  event.preventDefault()
  void stageForBox(id, () => addPasted(id, files))
}

function onRemove(id: string): void {
  if (boxKey.value) removeAttachment(boxKey.value, id)
}

function onKnowledge(id: string, checked: boolean): void {
  if (boxKey.value) setKnowledge(boxKey.value, id, checked)
}

function attach(): void {
  const id = boxKey.value
  if (id && !chatUnavailable()) void stageForBox(id, () => pickFiles(id))
}

// The record button. A recording belongs to the conversation it started in: switching or leaving keeps the take there.
const recording = computed(() => recorder.phase === 'recording' || recorder.phase === 'saving')
const recordLabel = computed(() => (recorder.phase === 'starting' ? 'Starting the microphone…' : 'Record a voice note'))
function record(): void {
  if (boxKey.value && !chatUnavailable()) void startRecording(boxKey.value)
}
watch(boxKey, () => {
  if (recorder.phase !== 'idle') void stopRecording(true)
})
onUnmounted(() => {
  if (recorder.phase !== 'idle') void stopRecording(true)
})

// The same spot can turn into Stop between clicks of a double-click. Chromium may
// restart the click count at one on the replacement button. Keyboard clicks have detail 0.
let lastSendClick = -Infinity
function clickSend(event: MouseEvent): void {
  if (event.detail > 0) lastSendClick = event.timeStamp
  void submit(commandKey(event))
}
async function stopTask(event: MouseEvent): Promise<void> {
  if (!running.value || stopDisabled.value || commandKey(event)) return
  if (event.detail > 1 || (stopOnly.value && event.detail > 0 && event.timeStamp - lastSendClick < 500)) return
  await stop()
}

async function closeReport(): Promise<void> {
  state.panel = null
  await nextTick()
  document.querySelector<HTMLTextAreaElement>('textarea[aria-label="Message"]')?.focus()
}
</script>

<template>
  <p class="report-announcement" role="status" aria-live="polite" aria-atomic="true">{{ reportAnnouncement }}</p>
  <div v-if="state.panel" class="panel" role="region" :aria-label="state.panel.title">
    <div class="panel-head">
      <strong>{{ state.panel.title }}</strong>
      <button type="button" class="ghost" aria-label="Close command report" @click="closeReport">Close</button>
    </div>
    <pre class="panel-text"><template v-for="(part, index) in panelParts" :key="index"><strong v-if="part.bold"><code v-if="part.code">{{ part.text }}</code><template v-else>{{ part.text }}</template></strong><code v-else-if="part.code">{{ part.text }}</code><template v-else>{{ part.text }}</template></template></pre>
  </div>
  <form
    :class="['composer-form', { dragging }]"
    @submit.prevent="submit()"
    @dragover.prevent="dragging = true"
    @dragleave="dragging = false"
    @drop.prevent="onDrop"
  >
    <div v-if="paletteOpen" class="composer-palette">
      <CommandPalette :commands="matches" :selected="selected" @pick="pick" />
      <p id="composer-palette-help" class="composer-help">Up/Down or Home/End to choose · Tab to complete · Enter to run · Escape to dismiss</p>
    </div>
    <AttachmentTray
      v-if="attachments.length"
      :items="attachments"
      @remove="onRemove"
      @knowledge="onKnowledge"
    />
    <div v-if="recording" class="recording" role="group" aria-label="Recording a voice note">
      <span class="recording-dot" aria-hidden="true"></span>
      <span class="recording-time" role="timer">{{ clock(recorder.elapsed) }}</span>
      <span class="recording-limit">of {{ clock(MAX_SECONDS) }}</span>
      <button type="button" class="primary" :disabled="recorder.phase === 'saving'" @click="stopRecording(true)">Done</button>
      <button type="button" class="ghost" :disabled="recorder.phase === 'saving'" @click="stopRecording(false)">Discard</button>
    </div>
    <p v-if="recorder.error" class="notice error" role="alert">{{ recorder.error }}</p>
    <div class="composer-box">
      <textarea
        ref="messageField"
        v-model="text"
        rows="1"
        aria-label="Message"
        aria-autocomplete="list"
        :aria-controls="paletteOpen && matches.length ? 'command-palette' : undefined"
        :aria-activedescendant="paletteOpen && matches[selected] ? `command-option-${matches[selected]?.name}` : undefined"
        :aria-invalid="composer.errors.length > 0 || failedAttachment ? true : undefined"
        :aria-describedby="['composer-help', paletteOpen ? 'composer-palette-help' : '', composer.errors.length ? 'composer-errors' : '', failedAttachment ? 'composer-attachment-error' : ''].filter(Boolean).join(' ')"
        :placeholder="placeholder"
        :disabled="!boxKey && !chatUnavailable()"
        @keydown="onKey"
        @paste="onPaste"
      />
      <div class="composer-actions">
        <button type="button" class="composer-icon" aria-label="Attach files" title="Attach files" :disabled="!boxKey || chatUnavailable()" @click="attach">
          <Icon name="plus" :size="20" :stroke="1.7" />
        </button>
        <button v-if="!recording" type="button" class="composer-icon" :aria-label="recordLabel" :title="recordLabel" :disabled="!boxKey || chatUnavailable() || recorder.phase !== 'idle'" @click="record">
          <Icon name="mic" :size="18" :stroke="1.7" />
        </button>
        <span class="action-space" />
        <HeaderModelSwitcher v-if="core?.model" :model="core.model" />
        <div class="buttons" :class="{ paired: running && !stopOnly }">
        <button v-if="running" ref="stopButton" type="button" class="danger composer-stop" :aria-label="stopping ? stoppingLabel : 'Stop the current task'" :title="stopping ? stoppingLabel : `Stop the current task (${shortcutLabel('.')})`" :aria-disabled="stopDisabled" @click="stopTask">
          <Icon name="stop" :size="22" :stroke="2.4" />
        </button>
        <button v-if="!stopOnly" ref="sendButton" type="submit" class="primary composer-send" :aria-label="buttonLabel" :title="buttonTitle" aria-describedby="composer-help" :disabled="!busy && !canSend && !matches.length" :aria-disabled="busy" @click.prevent="clickSend">
          <Icon name="send" :size="18" :stroke="2.4" />
        </button>
        </div>
      </div>
    </div>
    <div ref="measurement" class="composer-measurement" aria-hidden="true"></div>
    <p id="composer-help" class="composer-help">{{ keyHelp }} · Shift+Enter for a new line · / for commands<template v-if="running && !stopOnly"> · {{ shortcutLabel('.') }} to stop</template></p>
    <p v-if="composer.errors.length" id="composer-errors" class="notice error" role="alert">{{ composer.errors.join(' ') }}</p>
    <p v-if="chatUnavailable()" class="notice" role="status">{{ unavailableText('Chat') }} Sending messages and attachments is unavailable.</p>
    <p v-if="setupNote" class="notice setup-note" role="status" data-testid="composer-setup-note">
      {{ setupNoteText }}
      <button v-if="state.setupReminderHidden" type="button" class="ghost" :disabled="settingUp" @click="showSetup">Show setup</button>
    </p>
    <p v-else-if="loadError" class="notice error" role="alert">
      Couldn't load from Odin: {{ loadError }}
      <button type="button" class="ghost" @click="retry">Retry</button>
    </p>
    <p v-else-if="state.startingChat && state.homeDraft" class="notice" role="status">Starting chat…</p>
    <p v-else-if="loading" class="notice" role="status">Loading this conversation…</p>
    <p v-else-if="uploading" class="notice" role="status">Waiting for attachments to finish uploading…</p>
    <p v-if="failedAttachment" id="composer-attachment-error" class="notice error" role="status">
      <template v-if="failedNotes.length">Your recording is still in this window. Nothing was sent.
        <template v-for="note in failedNotes" :key="note.id">
          <button v-if="note.retryable" type="button" class="ghost" :disabled="!ready" :aria-describedby="`attachment-status-${note.id}`" @click="retryRecording(note.id)">
            Retry voice note upload<span v-if="failedNotes.length > 1"> ({{ note.name }})</span>
          </button>
        </template>
      </template>
      <template v-if="attachments.some((a) => !a.voiceNote && a.status === 'failed')">Remove the attachment that failed before sending.</template>
    </p>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>
  </form>
</template>

<style scoped>
.report-announcement { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
.composer-help { font-size: .8rem; color: var(--muted); margin: .4rem 0; }
.composer-box { flex-wrap: nowrap; align-items: flex-end; }
.composer-box .buttons { flex: none; position: relative; width: 38px; height: 38px; }
.composer-box .buttons.paired { width: 82px; }
.buttons .composer-stop, .buttons .composer-send { position: absolute; top: 0; }
.buttons .composer-stop { left: 0; }
.buttons .composer-send { right: 0; }
@media (prefers-reduced-motion: no-preference) {
  .composer-box .buttons { transition: width 175ms cubic-bezier(.2,.8,.2,1); }
  .buttons.paired .composer-send { animation: reveal-send 160ms ease-out both; }
}
@keyframes reveal-send { from { opacity: 0; transform: scale(.74); } to { transform: scale(1); } }
.composer-box .composer-send, .composer-box .composer-stop { width: 38px; padding: 0; }
.composer-icon { flex-shrink: 0; }
/* High zoom reserves room for header, history, hint and connection bar.
   Measurement honors this cap and scrolls internally, never clips. */
@media (max-height: 450px) {
  .composer-box textarea { max-height: max(38px, calc(100dvh - 282px)); }
}
textarea:focus-visible, button:focus-visible, input:focus-visible { outline: 2px solid var(--accent, #91baff); outline-offset: 3px; }
/* The outer frame owns the message field's focus cue; buttons keep their own ring. */
.composer-box textarea:focus-visible { outline: none; box-shadow: none; }
button[aria-disabled="true"] { opacity: .65; }
.recording { display: flex; align-items: center; gap: .5rem; margin: 0 0 .4rem; }
.recording-dot { width: .6rem; height: .6rem; border-radius: 50%; background: var(--danger, #e5484d); animation: recording-pulse 1.2s ease-in-out infinite; }
.recording-time { font-variant-numeric: tabular-nums; font-weight: 600; }
.recording-limit { color: var(--muted); font-size: .85rem; margin-right: auto; }
@keyframes recording-pulse { 50% { opacity: .35; } }
@media (prefers-reduced-motion: reduce) { .recording-dot { animation: none; } }
</style>
