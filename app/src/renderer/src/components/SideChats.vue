<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { SideThread } from '../../../shared/api'
import { send, state, type ComposerMode } from '../store'
import { assistantName } from '../assistant-name'
import { workingCaption } from '../activity-preferences'
import { observeComposer } from '../composer-geometry'
import { commandKey, shortcutLabel } from '../shortcuts'
import { isSending } from '../stores/composer'
import { activeSession, chooseSide, MAX_SIDE_TEXT, MAX_THREADS, reportTarget, requestSide, sessionFor } from '../stores/side-chats'
import Icon from './Icon.vue'
import Message from './Message.vue'
import WelcomeMark from './WelcomeMark.vue'
import WorkingOrbit from './WorkingOrbit.vue'

const session = computed(() => state.activeId ? sessionFor(state.activeId) : null)
const ready = computed(() => !!session.value && activeSession(session.value))
const snapshot = computed(() => session.value?.snapshot)
const threads = computed(() => snapshot.value?.threads ?? [])
const thread = computed(() => threads.value.find(t => t.id === session.value?.selected))
const running = computed(() => state.activeId ? state.views[state.activeId]?.running : null)
const busy = computed(() => !!session.value?.pending && session.value.pending !== 'list')
const full = computed(() => threads.value.length >= MAX_THREADS)
const draft = computed({
  get: () => session.value?.drafts.get(thread.value?.id ?? '') ?? '',
  set: (value: string) => session.value?.drafts.set(thread.value?.id ?? '', value)
})
const valid = (text: string) => !!text.trim() && text.trim().length <= MAX_SIDE_TEXT
const available = computed(() => thread.value?.available ?? snapshot.value?.available)
const canAsk = computed(() => ready.value && available.value && !busy.value && !thread.value?.running &&
  !report.value?.sending && (thread.value || !full.value) && valid(draft.value))
const last = computed(() => thread.value?.messages.at(-1))
const report = computed(() => last.value?.draft_to_main ? session.value?.reports.get(last.value.id) : undefined)
const changed = computed(() => session.value && report.value?.target !== reportTarget(session.value.cid))
const canReport = computed(() => ready.value && !busy.value && report.value && !report.value.resolved &&
  !report.value.sending && !changed.value && !isSending(state.activeId) && valid(report.value.text))
const question = ref<HTMLTextAreaElement>()
const mirror = ref<HTMLDivElement>()
const scroller = ref<HTMLElement>()
const confirming = ref('')
const preview = (item: SideThread) => session.value?.drafts.get(item.id)?.trim() || item.messages.at(-1)?.text.slice(0, 130) || ''

function reload(): void {
  if (session.value && ready.value && !busy.value) void requestSide(session.value, 'list')
}
watch([session, ready, () => state.recoveryEpoch, () => running.value?.request_id], reload, { immediate: true })
const polling = computed(() => ready.value && (threads.value.some(t => t.running) || !!(running.value && !snapshot.value?.available)))
watch([session, polling], (_, __, cleanup) => {
  if (!polling.value) return
  const timer = setInterval(() => { if (!document.hidden && !session.value?.pending) reload() }, 1000)
  cleanup(() => clearInterval(timer))
}, { immediate: true })
watch([session, ready], (_, __, cleanup) => {
  const s = session.value
  if (!s || !ready.value) return
  cleanup(() => { if (s.pending === 'list') { s.serial++; s.pending = null } })
}, { immediate: true })
watch([question, mirror], ([field, measurement], _, cleanup) => {
  if (!field || !measurement || typeof getComputedStyle !== 'function') return
  const geometry = observeComposer(field, measurement)
  const unwatch = watch(draft, geometry.update, { flush: 'post' })
  cleanup(() => { unwatch(); geometry.dispose() })
}, { flush: 'post' })
watch([session, () => session.value?.overview, () => thread.value?.id], () => { confirming.value = '' })
watch([question, () => thread.value?.id, () => last.value?.id], ([field, id], [before, previous]) => {
  if (!field) return
  const opening = field !== before || id !== previous
  const area = scroller.value
  const follow = opening || last.value?.role === 'user' || (area && area.scrollHeight - area.clientHeight - area.scrollTop < 50)
  void nextTick(() => {
    if (field !== question.value) return
    if (opening) field.focus?.({ preventScroll: true })
    if (follow && scroller.value) scroller.value.scrollTop = scroller.value.scrollHeight
  })
})

async function ask(): Promise<void> {
  const s = session.value, t = thread.value, text = draft.value
  if (!s || !canAsk.value) return
  if (await requestSide(s, 'ask', t, text) && s.drafts.get(t?.id ?? '') === text) s.drafts.delete(t?.id ?? '')
}
function stop(): void {
  if (session.value && thread.value?.running && !busy.value) void requestSide(session.value, 'stop', thread.value)
}
function key(event: KeyboardEvent): void {
  if (event.isComposing || event.shiftKey) return
  if (event.key === '.' && commandKey(event)) { event.preventDefault(); stop() }
  if (event.key !== 'Enter') return
  event.preventDefault()
  if (!event.repeat) void ask()
}
let lastClick = -Infinity
function askClick(event: MouseEvent): void {
  if (event.detail) lastClick = event.timeStamp
  void ask()
}
function stopClick(event: MouseEvent): void {
  if (event.detail > 1 || (event.detail && event.timeStamp - lastClick < 500)) return
  stop()
}
async function deliver(mode: ComposerMode): Promise<void> {
  const edit = report.value
  if (!edit || !canReport.value || (mode === 'steer' && !running.value)) return
  edit.sending = true
  edit.error = ''
  try {
    // send captures the checked active conversation and exact task synchronously.
    // Never use sendBox: a side message owns neither the main draft nor its files.
    if (await send(edit.text.trim(), mode)) edit.resolved = 'submitted'
    else edit.error = 'Not sent. Your draft is still here.'
  } catch { edit.error = 'Delivery was not confirmed. Check the main chat before retrying.' }
  finally { edit.sending = false }
}
</script>

<template>
  <section class="side-chats" aria-label="Side chats">
    <p v-if="!session" role="status">Open a conversation first.</p>
    <p v-else-if="!ready" role="status">Waiting for this conversation…</p>
    <template v-else>
      <p v-if="session.error" class="warn" role="alert">{{ session.error }} <button v-if="!snapshot" class="ghost" @click="reload">Retry</button></p>
      <p v-if="session.readError" class="warn" role="alert">{{ session.readError }} <button class="ghost" @click="reload">Retry</button></p>
      <p v-else-if="!snapshot && !session.error" role="status">Loading side chats…</p>
      <div v-if="session.overview" class="side-list">
        <button class="side-new" :disabled="full || busy" @click="chooseSide(session, '')"><Icon name="compose" :size="17" /> New side chat</button>
        <p v-if="full">Dismiss one of your eight side chats to start another.</p>
        <div v-for="item of threads" :key="item.id" class="side-entry">
          <template v-if="confirming === item.id">
            <span>Delete this side chat and its draft?</span>
            <button class="ghost" @click="confirming = ''">Cancel</button>
            <button class="danger" :disabled="busy" @click="requestSide(session, 'dismiss', item)">Delete</button>
          </template>
          <template v-else>
            <button class="side-open" :aria-label="`Open side chat: ${item.title}`" @click="chooseSide(session, item.id)">
              <strong>{{ item.title }}</strong>
              <span v-if="item.running">Working…</span>
              <span v-else><b v-if="session.drafts.get(item.id)?.trim()">Draft · </b>{{ preview(item) }}</span>
            </button>
            <button v-if="!item.running" class="icon-btn" :disabled="busy || session.reports.get(item.messages.at(-1)?.id ?? '')?.sending" :aria-label="`Delete side chat: ${item.title}`" title="Delete side chat" @click="confirming = item.id"><Icon name="trash" :size="15" /></button>
          </template>
        </div>
      </div>
      <template v-else-if="snapshot">
        <div v-if="thread" ref="scroller" class="message-scroll" tabindex="0" aria-label="Side messages">
          <div class="message-content">
            <template v-for="message in thread.messages" :key="message.id">
              <Message :conversation-id="session.cid" :message="message" actions copy-only />
              <div v-if="message.id === last?.id && report && !report.resolved" class="handoff">
                <textarea v-if="report.editing" v-model="report.text" aria-label="Message to main" rows="4" :maxlength="MAX_SIDE_TEXT" :disabled="report.sending" />
                <small v-if="report.error" class="warn" role="alert">{{ report.error }}</small>
                <small v-if="changed && !report.sending" role="status">Main task changed. <button class="ghost" @click="report.target = reportTarget(session.cid)">Use current target</button></small>
                <div class="choices">
                  <button v-if="running" class="primary" :disabled="!canReport" @click="deliver('steer')">Steer main</button>
                  <button :class="running ? 'ghost' : 'primary'" :disabled="!canReport" @click="deliver('queue')">{{ running ? 'Queue' : 'Send to main' }}</button>
                  <button v-if="!report.editing" class="ghost" :disabled="report.sending" @click="report.editing = true">Edit</button>
                  <button class="icon-btn" aria-label="Discard draft" :disabled="report.sending" @click="report.resolved = 'dismissed'"><Icon name="close" :size="14" /></button>
                </div>
              </div>
              <small v-else-if="session.reports.get(message.id)?.resolved === 'submitted'" class="receipt" role="status">Submitted to main</small>
            </template>
            <div v-if="thread.running" class="working-line" role="status"><WorkingOrbit /><span class="sr-only">{{ assistantName() }} is working…</span>{{ workingCaption(last?.id ?? thread.id) }}</div>
            <p v-if="thread.error" :class="{ warn: thread.error !== 'Stopped.' }" role="status">{{ thread.error }}</p>
          </div>
        </div>
        <p v-else class="welcome"><WelcomeMark :size="42" />What's on your mind?</p>
        <div class="composer">
          <div class="composer-form">
            <div class="composer-box">
              <textarea :key="session.cid + ':' + session.selected" ref="question" v-model="draft" rows="1" aria-label="Side message" :placeholder="`Message ${assistantName()}`" @keydown="key" />
              <div class="composer-actions">
                <span class="action-space" />
                <button v-if="thread?.running" class="danger composer-stop" :disabled="busy" aria-label="Stop side reply" :title="`Stop side reply (${shortcutLabel('.')})`" @click="stopClick"><Icon name="stop" :size="22" :stroke="2.4" /></button>
                <button v-else class="primary composer-send" :disabled="!canAsk" aria-label="Send side message" title="Send side message (Enter)" @click="askClick"><Icon name="send" :size="18" :stroke="2.4" /></button>
              </div>
            </div>
            <div ref="mirror" class="composer-measurement" aria-hidden="true" />
            <p v-if="!available && !session.error" class="notice" role="status">{{ thread ? 'The model changed. Start a new side chat.' : snapshot.reason || 'No main messages are available yet.' }}</p>
            <p v-else-if="!thread && full" class="notice">Delete a side chat to make room.</p>
            <p v-else-if="draft.trim().length > MAX_SIDE_TEXT" class="notice warn">Shorten your message to 16,000 characters.</p>
          </div>
        </div>
      </template>
    </template>
  </section>
</template>

<style scoped>
.side-chats { display: flex; flex-direction: column; flex: 1; min-height: 0; overflow-wrap: anywhere; }
.side-chats > p:not(.welcome), .side-list, .message-scroll, .composer { padding-inline: var(--pad); }
.message-scroll { padding-top: 4px; }
.message-content { display: flow-root; }
.welcome { margin: auto var(--pad) 8px; font-size: 21px; }
.welcome + .composer { margin-bottom: auto; }
.composer-box textarea { max-height: 18vh; outline: none; box-shadow: none; }
.composer { padding-bottom: 20px; }
/* Line up both composers when the main column has its keyboard hint. */
@media (min-width: 1101px) {
  .message-scroll + .composer { padding-bottom: calc(21px + 11.5px * 1.55); }
}
.side-list { overflow: auto; min-height: 0; padding-block: 12px; }
.side-entry, .side-new, .choices { display: flex; gap: 6px; align-items: center; }
.side-new, .side-open { padding: 11px; text-align: left; background: none; border: 0; font-size: 14px; }
.side-new { width: 100%; gap: 10px; font-weight: 550; margin-bottom: 6px; }
.side-open { flex: 1; min-width: 0; }
.side-open strong, .side-open span { display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.side-open span, .receipt { color: var(--muted); font-size: 13px; margin-top: 5px; }
.side-open b { color: var(--accent-text); }
.side-entry, .side-new { border-radius: var(--radius); }
.side-entry:hover, .side-new:hover:not(:disabled) { background: var(--over); }
.side-open:hover { background: none; }
.side-entry .icon-btn:not(:focus-visible) { opacity: .6; }
.handoff, .receipt { display: grid; gap: 8px; margin: -10px 0 22px; }
.handoff textarea { width: 100%; font: inherit; }
.choices { flex-wrap: wrap; }
.choices button { font-size: 13px; padding: 6px 10px; }
.warn { color: var(--warn); }
@media (max-height: 620px) {
  .welcome { font-size: 16px; }
  .welcome :deep(img) { display: none; }
  .composer { padding-block: 4px 8px; }
}
</style>
