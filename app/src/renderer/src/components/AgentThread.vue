<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import type { AgentThread, WorkItem } from '../../../shared/api'
import { odin } from '../bridge'
import { select, state } from '../store'
import { assistantName } from '../assistant-name'
import { blocks, description, elapsed, metadata, phase, status, uncertain } from '../agents'
import { work, workKey, controlWork, isActive, loadWork } from '../stores/work'
import { retryLabel } from '../retry-wait'
import { toolLabel } from '../tool-label'
import { renderMarkdown } from '../markdown'
import { onCodeCopyClick } from '../code-copy'
import AgentMark from './AgentMark.vue'
import WelcomeMark from './WelcomeMark.vue'
import Icon from './Icon.vue'

const props = defineProps<{ item: WorkItem; parent?: string; now: number }>()
const snapshot = ref<AgentThread | null>(null)
const rows = computed(() => blocks(snapshot.value))
const scroll = ref<HTMLElement | null>(null)
const footer = ref<HTMLElement | null>(null)
const loaded = ref(false)
const error = ref('')
const busy = computed(() => Boolean(work.busy[workKey(props.item)]))
const running = computed(() => isActive(props.item))
const canSteer = computed(() => running.value && props.item.actions.includes('steer') && !error.value)
const stopAction = computed(() => props.item.actions.find(a => a === 'cancel' || a === 'stop'))
const stopLabel = computed(() => running.value ? 'Stop agent' : 'Stop remaining work')
const draft = computed({ get: () => work.drafts[props.item.id] ?? '', set: text => { work.drafts[props.item.id] = text } })
const canSend = computed(() => canSteer.value && !busy.value && !!draft.value.trim())
watch([canSteer, stopAction, busy, () => props.item.actions.includes('dismiss')], async () => {
  const active = document.activeElement
  if (!active || !footer.value?.contains?.(active)) return
  await nextTick()
  if (document.activeElement === document.body && (!active.isConnected || active.matches?.(':disabled'))) {
    scroll.value?.focus()
  }
})
const note = computed(() => {
  const value = work.notes[workKey(props.item)] ?? ''
  if (!value.startsWith('Steer queued;')) return value
  // The thread's queued/consumed row supersedes the original receipt.
  const sequence = Number(value.match(/sequence (\d+)/)?.[1])
  if (snapshot.value?.rows.some(row => row.kind === 'steer' && row.sequence === sequence)) return ''
  return running.value ? 'Steer queued.' : 'Steer was queued. Delivery not confirmed.'
})
const wait = computed(() => Math.max(0, Math.ceil(Number(metadata(props.item).retry_at || 0) - props.now / 1000)))
const time = (at?: string | number | null) => {
  const date = new Date(typeof at === 'number' ? at * 1000 : at ?? '')
  return Number.isFinite(date.getTime()) ? date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : ''
}
const actor = computed(() => metadata(props.item).parent_id ? 'Parent agent' : assistantName())
let timer: ReturnType<typeof setTimeout> | undefined
let epoch = 0
let previous = ''
// Each instance is keyed by immutable work id. A late reply cannot put a
// different agent's content or controls into this panel. No background polling.
async function read(): Promise<void> {
  clearTimeout(timer)
  const mine = ++epoch
  const item = props.item
  if (!item.conversation_id) { loaded.value = true; return }
  try {
    const result = await odin.workList({ kind: 'agent', agent_id: item.id, conversation_id: item.conversation_id })
    if (mine !== epoch) return
    if (!result.ok) { snapshot.value = null; error.value = result.error.message; return }
    const fresh = result.result.items.find(i => i.kind === 'agent' && i.id === item.id && i.conversation_id === item.conversation_id)
    if (!fresh) { snapshot.value = null; error.value = 'This agent is no longer available.'; return }
    if (fresh.state !== props.item.state) void loadWork()
    error.value = ''
    const data = result.result.thread ?? null
    const revision = JSON.stringify(data)
    if (revision !== previous || (data && !snapshot.value)) {
      const el = scroll.value
      const follow = !loaded.value || !el || el.scrollHeight - el.scrollTop - el.clientHeight < 36
      previous = revision
      snapshot.value = data
      if (follow && el) void nextTick(() => { if (epoch === mine) el.scrollTop = el.scrollHeight })
    }
  } catch {
    if (mine === epoch) error.value = 'Could not refresh this agent. Check your connection.'
  } finally {
    if (mine === epoch) {
      loaded.value = true
      if (running.value && !error.value) timer = setTimeout(tick, 1200)
    }
  }
}
function tick(): void {
  if (document.hidden) timer = setTimeout(tick, 1500)
  else void read()
}
defineExpose({ read })
// Reload even when the agent card itself hasn't changed. A failed poll stops
// the timer, and reconnect otherwise refreshes only the list of cards.
watch(() => [state.app.link, state.recoveryEpoch] as const, ([link]) => {
  if (link === 'ready') void read()
})
watch(() => [props.item.state, metadata(props.item).last_consumed_sequence, metadata(props.item).inbox_sequence, props.item.settlement?.state].join('|'), () => void read(), { immediate: true })
onBeforeUnmount(() => { epoch++; clearTimeout(timer) })

async function openParent(event: MouseEvent): Promise<void> {
  const id = props.item.conversation_id
  if (!id) return
  const button = event.currentTarget
  await select(id)
  if (state.activeId !== id || document.activeElement !== button) return
  work.open = false
  await nextTick()
  document.getElementById('conversation-history')?.focus()
}

async function send(): Promise<void> {
  if (!canSend.value) return
  const item = props.item, text = draft.value
  if (await controlWork(item, 'steer', text)) {
    if (work.drafts[item.id] === text) delete work.drafts[item.id]
    if (work.selected === item.id && scroll.value) {
      scroll.value.scrollTop = scroll.value.scrollHeight
      await read()
    }
  }
}
function enter(event: KeyboardEvent): void {
  if (event.isComposing || event.shiftKey) return
  event.preventDefault()
  void send()
}
</script>

<template>
  <div class="agent-thread">
    <header class="identity">
      <AgentMark :title="item.title" :size="39" />
      <div><h2 :title="item.title">{{ item.title }}</h2>
        <div class="state-line"><i v-if="running" class="agent-spin" /><span role="status" class="status-text">{{ status(item, now) }}</span>
          <span v-if="elapsed(item, now)" aria-live="off">· &nbsp;{{ elapsed(item, now) }}</span>
          <span v-if="!running && status(item, now) === 'Needs attention'">· {{ item.state }}</span>
        </div>
      </div>
      <button v-if="parent && item.conversation_id" class="parent work-link" :title="parent" @click="openParent"><Icon name="chats" :size="14" /><span>Parent chat · {{ parent }}</span></button>
      <div v-else class="parent">Parent chat unavailable</div>
    </header>
    <div ref="scroll" class="thread-body" tabindex="0" role="region" :aria-label="`Activity of ${item.title}`" @click="onCodeCopyClick">
      <p v-if="uncertain(item)" class="warn">The outcome is not confirmed.</p>
      <p v-if="error" role="alert" class="warn">{{ error }}</p>
      <p v-else-if="!loaded" class="hint">Loading agent…</p>
      <template v-else-if="!snapshot">
        <p v-if="description(item) && !uncertain(item)" class="plain">{{ description(item) }}</p>
        <p class="hint">No thread was saved for this agent.</p>
      </template>
      <template v-if="snapshot">
        <article v-if="snapshot.goal"><div class="by"><WelcomeMark :size="22" /><strong>{{ actor }}</strong><time>{{ time(item.started_at) }}</time></div><div class="plain">{{ snapshot.goal }}</div></article>
        <p v-if="snapshot.partial" class="hint">Showing recent activity. Some earlier details are unavailable.</p>
        <template v-for="(row, index) in rows" :key="row.key">
          <details v-if="row.kind === 'calls'" class="agent-calls">
            <summary><Icon name="chevron" :size="13" />{{ row.calls.length }} tool {{ row.calls.length === 1 ? 'call' : 'calls' }}
              <span v-if="row.calls.some(c => !['succeeded','pending'].includes(c.status))" class="warn">· Check details</span>
            </summary>
            <details v-for="call of row.calls" :key="call.id" class="agent-call">
              <summary><Icon name="chevron" :size="12" /><span>{{ toolLabel(call) }}</span><code>{{ call.tool }}</code></summary>
              <div class="hint">{{ call.status === 'pending' ? running ? 'Awaiting result' : 'No result recorded' : call.status.replaceAll('_', ' ') }}</div>
              <strong>Arguments</strong><pre>{{ call.arguments }}</pre>
              <template v-if="call.output"><strong>Output</strong><pre>{{ call.output }}</pre></template>
            </details>
          </details>
          <article v-else-if="row.line.kind === 'steer'" class="agent-steer">
            <div class="plain" :class="{ queued: row.line.queued }">{{ row.line.text }}</div>
            <small>You · {{ time(row.line.at) }}{{ row.line.queued ? running ? ' · Queued' : ' · Not read' : '' }}</small>
          </article>
          <article v-else>
            <div class="by">
              <template v-if="row.line.kind === 'parent'"><WelcomeMark :size="22" /><strong>{{ actor }}</strong></template>
              <template v-else><AgentMark :title="item.title" :size="22" /><strong>{{ item.title }}</strong></template>
              <span v-if="row.line.kind === 'result'">{{ item.state === 'completed' ? 'Final result' : 'Partial result' }}</span>
              <span v-if="row.line.kind === 'update' && row.line.sent_back" class="warn">Sent back for more work</span>
              <span v-if="row.line.kind === 'report'">Report</span><time>{{ time(row.line.at) }}</time>
            </div>
            <div v-if="row.line.kind === 'result'" class="md" v-html="renderMarkdown(row.line.text)" />
            <div v-else class="plain" :class="{ warn: row.line.kind === 'error' }">{{ row.line.text }}</div>
          </article>
        </template>
      </template>
      <div v-if="running" class="agent-progress"><span aria-hidden="true">✦</span>{{ wait ? retryLabel(wait) : phase(item) }}</div>
    </div>
    <footer ref="footer">
      <form v-if="canSteer || stopAction" @submit.prevent="send">
        <textarea v-if="canSteer" v-model="draft" :readonly="busy" :aria-label="`Steer agent: ${item.title}`" :placeholder="`Steer ${item.title}…`" rows="1" @keydown.enter="enter" />
        <div class="agent-actions">
          <button v-if="stopAction" type="button" class="stop-agent" :disabled="busy" :aria-label="`${stopLabel}: ${item.title}`" title="Stops the agent, its descendants and their jobs" @click="controlWork(item, stopAction)"><Icon name="stop" :size="15" />{{ stopLabel }}</button>
          <button v-if="canSteer" type="submit" class="agent-send" :aria-label="`Send steer to agent: ${item.title}`" title="Send steer (Enter) · New line (Shift+Enter)" :aria-disabled="!canSend"><Icon name="send" :size="18" /></button>
        </div>
      </form>
      <button v-else-if="item.actions.includes('dismiss')" class="ghost" :disabled="busy" @click="controlWork(item, 'dismiss')">Dismiss from Work</button>
      <p v-if="note" role="status">{{ note }}</p>
      <p v-else-if="canSteer">Only this agent receives your steer. The agent reads this at its next step.</p>
      <p v-else-if="!running">Read-only · {{ item.state === 'completed' ? 'Agent finished' : 'Agent no longer running' }}</p>
    </footer>
  </div>
</template>

<style scoped>
.agent-thread { flex: 1; min-height: 0; display: flex; flex-direction: column; overflow-wrap: anywhere; }
.identity { display: grid; grid-template-columns: auto minmax(0,1fr); align-items: center; gap: 12px; padding: 17px var(--pad) 14px; border-block: 1px solid var(--line); }
h2 { font-size: 17px; margin: 0; font-weight: 600; }
h2, .parent span, .by strong { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.state-line, .by, .parent, .agent-actions, .stop-agent, .agent-progress, summary { display: flex; align-items: center; gap: 8px; color: var(--muted); font-size: 12px; }
.state-line { color: var(--accent-text); }
.state-line span:not(.status-text) { color: var(--muted); }
.parent { grid-column: span 2; }
button.parent { color: var(--accent-text); min-width: 0; }
button.parent:hover { text-decoration: underline; }
.thread-body { flex: 1; min-height: 0; overflow-y: auto; overscroll-behavior: contain; padding: 21px var(--pad); line-height: 1.6; }
.thread-body:focus-visible { outline-offset: -3px; }
.by { margin-bottom: 8px; }
.by strong { font-size: 13px; font-weight: 600; color: var(--fg); }
.by span, time { white-space: nowrap; }
article { margin: 0 0 20px; }
.plain { white-space: pre-wrap; }
.agent-steer { display: flex; flex-direction: column; align-items: flex-end; gap: 4px; }
.agent-steer .plain { background: var(--bubble); padding: 9px 14px; border-radius: 17px; max-width: 90%; }
small, .queued, .hint, footer { font-size: 12px; color: var(--muted); }
.agent-calls { margin: 12px 0; }
summary { cursor: pointer; list-style: none; font-size: 13px; padding: 3px 0; }
summary:hover { color: var(--fg); }
details[open] > summary .icon { transform: rotate(90deg); }
.agent-call { padding: 6px; border-bottom: 1px solid var(--line); font-size: 12px; }
.agent-call summary span { color: var(--fg); flex: 1; }
.agent-call code { font-size: 11px; max-width: 40%; }
.agent-call pre { overflow: auto; white-space: pre-wrap; max-height: 280px; background: var(--code); border-radius: 8px; padding: 9px; margin-top: 4px; }
.agent-progress { font-size: 13px; gap: 11px; }
.agent-progress span { color: var(--accent-text); font-size: 18px; animation: agent-spin 4s linear infinite; }
footer { padding: 10px var(--pad) 15px; max-height: 43%; overflow: auto; }
footer p { margin: 10px 0 0; }
form { padding: 10px; background: var(--panel); border: 1px solid var(--rim); border-radius: 17px; }
form:focus-within { border-color: var(--accent-line); }
textarea { display: block; width: 100%; background: transparent; padding: 3px 5px 8px; border: 0; color: var(--fg); font-size: 14px; field-sizing: content; min-height: 34px; max-height: 120px; resize: none; outline: none; }
textarea::placeholder { color: var(--muted); }
.stop-agent { border: 0; background: transparent; padding: 4px; gap: 4px; }
.stop-agent:hover { color: var(--bad); }
.agent-send { display: grid; place-items: center; border: 0; border-radius: 50%; width: 30px; height: 30px; background: var(--fg); color: var(--side); margin-left: auto; }
.agent-send[aria-disabled=true] { opacity: .4; cursor: default; }
@media(max-height: 700px), (max-width: 1100px) {
  .identity { padding-block: 6px; gap: 4px 10px; } .thread-body { padding-block: 10px; }
  footer { padding-block: 5px; } form { padding: 5px 8px; }
}
@media(prefers-reduced-motion: reduce) { .agent-progress span { animation: none; } }
</style>
