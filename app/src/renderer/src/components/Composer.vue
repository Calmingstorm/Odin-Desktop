<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { observeComposer } from '../composer-geometry'
import { dispatch, matchCommands, parseCommand } from '../commands'
import { canAct, chatUnavailable, loadFailure, retry, send, showSetupReminder, state, stop, type ComposerMode } from '../store'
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
  attachmentsFor,
  box,
  composer,
  edit,
  isSending,
  pickFiles,
  removeAttachment,
  retryVoiceNote,
  runBoxCommand,
  sendBox,
  setKnowledge,
  showDraft
} from '../stores/composer'
import { MAX_SECONDS, clock, recorder, startRecording, stopRecording } from '../stores/recorder'
import AttachmentTray from './AttachmentTray.vue'
import CommandPalette from './CommandPalette.vue'
import Icon from './Icon.vue'
import { commandKey, shortcutLabel } from '../shortcuts'

// The box's text is its conversation's draft (stores/composer.ts); typing saves it.
const text = computed({ get: () => box.text, set: (value: string) => edit(value) })
const mode = ref<ComposerMode>('steer')
const busy = ref(false)
const dragging = ref(false)
const stopButton = ref<HTMLButtonElement | null>(null)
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
watch(running, async (active) => {
  if (active || document.activeElement !== stopButton.value) return
  await nextTick()
  if (document.activeElement === document.body) document.querySelector<HTMLTextAreaElement>('textarea[aria-label="Message"]')?.focus()
})
const { stopping, label: stoppingLabel } = useStoppingLabel()
// Until the open conversation's snapshot arrives, nothing is routed; the draft can still be edited.
const ready = computed(() => canAct(state.activeId))
const loadError = computed(() => loadFailure())
const loading = computed(() => state.app.link === 'ready' && Boolean(state.activeId) && !ready.value && !loadError.value)
const attachments = computed(() => attachmentsFor(state.activeId))
const uploading = computed(() => attachments.value.some((a) => a.status === 'uploading'))
const failedAttachment = computed(() => attachments.value.some((a) => a.status === 'failed'))
const failedNotes = computed(() => attachments.value.filter((a) => a.voiceNote && a.status === 'failed'))
function retryRecording(id: string): void {
  if (ready.value && state.activeId) void retryVoiceNote(state.activeId, id)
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
const matches = computed(() => (text.value.startsWith('/') && !text.value.includes('\n') ? matchCommands(text.value) : []))
const canSend = computed(
  () =>
    ready.value &&
    box.owner === state.activeId &&
    !busy.value &&
    // A send of this conversation's box is still out (perhaps from before the chat was left and reopened).
    !isSending(state.activeId) &&
    // A voice note being recorded isn't in the tray yet: Done adds it, then it can be sent.
    recorder.phase === 'idle' &&
    !uploading.value &&
    !failedAttachment.value &&
    (text.value.trim().length > 0 || attachments.value.some((a) => !a.held))
)
const buttonLabel = computed(() => (running.value ? (mode.value === 'steer' ? 'Steer' : 'Queue') : 'Send'))
const placeholder = computed(() =>
  chatUnavailable() ? 'Chat unavailable. Use /status or /usage for core reports.' : running.value ? (mode.value === 'steer' ? 'Steer the current task…' : 'Queue a follow-up…') : `Message ${assistantName()}… (/ for commands)`
)

// Each conversation keeps its own draft. While switching, the box belongs to no conversation until the next draft
// has loaded, so nothing typed or shown can be sent to the wrong one.
watch(
  () => state.activeId,
  (id) => {
    selected.value = 0
    void showDraft(id, () => state.activeId === id)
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
const submission = (): string => JSON.stringify([state.activeId, box.owner, box.text, mode.value,
  runningRequest.value ? [runningRequest.value.request_id, runningRequest.value.generation] : null, attachments.value])
const settingUp = ref(false)
async function showSetup(): Promise<void> {
  if (settingUp.value) return
  settingUp.value = true
  try { await showSetupReminder() } finally { settingUp.value = false }
}
async function submit(): Promise<void> {
  if (matches.value.length) return runCommand()
  if (!canSend.value) return
  busy.value = true
  try {
    if (codexSignInNeeded.value) {
      // Confirm with the core first: a stale reading must never hold a message back. The send belongs to this
      // conversation, its draft, attachments and mode: if any of them changes meanwhile, nothing is sent.
      const binding = submission()
      await refreshStatus()
      if (codexSignInNeeded.value) { setupBlocked.value = true; return }
      if (submission() !== binding) return
    }
    await sendBox(state.activeId, (body, refs) => send(body, running.value ? mode.value : 'queue', refs))
  } finally { busy.value = false }
}

async function runCommand(): Promise<void> {
  if (busy.value) return
  const command = matches.value[selected.value]
  if (!command) return
  const { arg } = parseCommand(text.value)
  busy.value = true
  await runBoxCommand(() => dispatch(command, arg))
  busy.value = false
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
    void submit()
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
  if (files.length && state.activeId) void addFiles(state.activeId, files)
}

function onPaste(event: ClipboardEvent): void {
  if (chatUnavailable()) return
  const files = Array.from(event.clipboardData?.files ?? [])
  if (!files.length || !state.activeId) return // ordinary text paste
  event.preventDefault()
  void addPasted(state.activeId, files)
}

function onRemove(id: string): void {
  if (state.activeId) removeAttachment(state.activeId, id)
}

function onKnowledge(id: string, checked: boolean): void {
  if (state.activeId) setKnowledge(state.activeId, id, checked)
}

function attach(): void {
  if (state.activeId && !chatUnavailable()) void pickFiles(state.activeId)
}

// The record button. A recording belongs to the conversation it started in: switching or leaving keeps the take there.
const recording = computed(() => recorder.phase === 'recording' || recorder.phase === 'saving')
const recordLabel = computed(() => (recorder.phase === 'starting' ? 'Starting the microphone…' : 'Record a voice note'))
function record(): void {
  if (state.activeId && !chatUnavailable()) void startRecording(state.activeId)
}
watch(() => state.activeId, () => {
  if (recorder.phase !== 'idle') void stopRecording(true)
})
onUnmounted(() => {
  if (recorder.phase !== 'idle') void stopRecording(true)
})

async function stopTask(event: MouseEvent): Promise<void> {
  if (stopping.value) return
  const button = event.currentTarget as HTMLButtonElement
  const wasFocused = document.activeElement === button
  await stop()
  await nextTick()
  if (wasFocused && !button.isConnected && document.activeElement === document.body) {
    document.querySelector<HTMLTextAreaElement>('textarea[aria-label="Message"]')?.focus()
  }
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
    :class="['composer-form', { dragging, stopping }]"
    @submit.prevent="submit"
    @dragover.prevent="dragging = true"
    @dragleave="dragging = false"
    @drop.prevent="onDrop"
  >
    <div v-if="running" class="mode" role="radiogroup" :aria-label="`While ${assistantName()} is working`">
      <label><input v-model="mode" name="composer-mode" type="radio" value="steer" /> Steer the current task</label>
      <label><input v-model="mode" name="composer-mode" type="radio" value="queue" /> Queue as a follow-up</label>
    </div>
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
    <div class="row composer-box">
      <button type="button" class="composer-icon" aria-label="Attach files" title="Attach files" :disabled="!state.activeId || chatUnavailable()" @click="attach">
        <Icon name="attach" :size="18" />
      </button>
      <button v-if="!recording" type="button" class="composer-icon" :aria-label="recordLabel" :title="recordLabel" :disabled="!state.activeId || chatUnavailable() || recorder.phase !== 'idle'" @click="record">
        <Icon name="mic" :size="18" />
      </button>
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
        :disabled="!state.activeId && !chatUnavailable()"
        @keydown="onKey"
        @paste="onPaste"
      />
      <div class="buttons">
        <button v-if="running" ref="stopButton" type="button" class="danger composer-stop" :aria-label="stopping ? stoppingLabel : 'Stop the current task'" :title="stopping ? stoppingLabel : `Stop the current task (${shortcutLabel('.')})`" :aria-disabled="stopping" @click="stopTask">
          <Icon name="stop" :size="14" :stroke="2.4" />{{ stopping ? stoppingLabel : 'Stop' }}
        </button>
        <button type="submit" :class="['primary', 'composer-send', { labelled: running }]" :aria-label="buttonLabel" :title="buttonLabel" :disabled="!busy && !canSend && !matches.length" :aria-disabled="busy">
          <Icon name="send" :size="18" :stroke="2.4" /><span v-if="running">{{ buttonLabel }}</span>
        </button>
      </div>
    </div>
    <div ref="measurement" class="composer-measurement" aria-hidden="true"></div>
    <p id="composer-help" class="composer-help">Enter to send · Shift+Enter for a new line · / for commands</p>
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
.composer-box textarea { box-sizing: border-box; flex: 1 1 0; min-width: 0; min-height: 38px; height: 38px; max-height: none; line-height: 20px; padding: 9px 6px; overflow-y: hidden; }
.composer-box .buttons { flex-shrink: 0; flex-wrap: nowrap; align-items: flex-end; }
.composer-icon { flex-shrink: 0; }
.composer-measurement { position: fixed; left: 0; top: 0; visibility: hidden; pointer-events: none; box-sizing: border-box; height: auto; min-height: 0; border: 0; white-space: pre-wrap; overflow-wrap: break-word; }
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
