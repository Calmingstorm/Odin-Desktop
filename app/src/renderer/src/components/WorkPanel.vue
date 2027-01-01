<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import WorkList from './WorkList.vue'
import AgentThread from './AgentThread.vue'
import AgentMark from './AgentMark.vue'
import Icon from './Icon.vue'
import { isActive, loadWork, work } from '../stores/work'
import { state } from '../store'
import { description, elapsed, groupsFor, metadata, status } from '../agents'
import { retryLabel } from '../retry-wait'
import { toolLabel } from '../tool-label'
import { previewLine } from '../../../shared/plain-text'
import { workAnnouncement } from '../work-accessibility'
import type { WorkItem } from '../../../shared/api'

const props = defineProps<{ modal?: boolean }>()
const panel = ref<HTMLElement | null>(null)
const refresh = ref<HTMLButtonElement | null>(null)
let opener: HTMLElement | null = null
const backButton = ref<HTMLButtonElement | null>(null)
const thread = ref<InstanceType<typeof AgentThread> | null>(null)
function onKey(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    event.preventDefault()
    event.stopPropagation()
    if (!props.modal && selected.value) back()
    else close()
  } else if (props.modal && event.key === 'Tab' && panel.value) {
    const stops = Array.from(panel.value.querySelectorAll<HTMLElement>('button:not(:disabled), textarea, summary, a[href], [tabindex="0"]'))
      .filter(el => el.getClientRects().length)
    const first = stops[0], last = stops.at(-1)
    if (document.activeElement === (event.shiftKey ? first : last)) {
      event.preventDefault()
      ;(event.shiftKey ? last : first)?.focus()
    }
  }
}
const closed = reactive(new Set<string>())
const now = ref(Date.now())
const agents = computed(() => work.items.filter(i => i.kind === 'agent'))
const groups = computed(() => groupsFor(agents.value, state.activeId, work.turn))
const otherCount = computed(() => work.items.length - agents.value.length)
const showOther = computed(() => work.tab === 'other' || (work.tab === 'auto' && !agents.value.length && otherCount.value > 0))
const selected = computed(() => agents.value.find(item => item.id === work.selected))
const announcement = ref('')
watch(() => groups.value.flatMap(group => group.agents.map(item => ({
  id: item.id, title: item.title, label: status(item, now.value)
}))), (rows, previous) => {
  if (selected.value || showOther.value) return
  const before = new Map(previous.map(row => [row.id, row.label]))
  const changes = rows.filter(row => before.has(row.id) && before.get(row.id) !== row.label)
  if (changes.length) announcement.value = workAnnouncement(changes.map(row => `${row.title}. ${row.label}.`))
})
const title = (cid: string) => state.conversations.find(chat => chat.id === cid)?.title
const waiting = (item: WorkItem) => Math.max(0, Math.ceil(Number(metadata(item).retry_at || 0) - now.value / 1000))
function preview(item: WorkItem): string {
  if (isActive(item) && waiting(item)) return retryLabel(waiting(item))
  const text = description(item)
  return /^[a-z]+(_[a-z]+)+$/.test(text) ? toolLabel({ tool: text, summary: text }) : previewLine(text)
}
function choose(tab: 'other' | 'agents'): void {
  work.turn = ''
  work.tab = tab
}
function back(): void {
  const id = work.selected
  work.selected = ''
  void nextTick(() => {
    const row = Array.from(panel.value?.querySelectorAll?.<HTMLButtonElement>('.agent-row') ?? []).find(el => el.dataset.agent === id)
    ;(row ?? refresh.value)?.focus?.()
  })
}
function reload(): void {
  void loadWork()
  void thread.value?.read()
}
watch(() => work.turn, () => { closed.clear() })
watch(() => work.selected, id => {
  if (id) void nextTick(() => backButton.value?.focus?.())
})
watch(selected, (item, previous) => { if (!item && previous) back() })
watch(() => agents.value.some(isActive), (active, _, cleanup) => {
  if (!active) return
  now.value = Date.now()
  let reading = false
  const timer = setInterval(async () => {
    if (document.hidden) return
    now.value = Date.now()
    if (reading || selected.value || showOther.value) return
    reading = true
    try { await loadWork() } finally { reading = false }
  }, 1500)
  cleanup(() => clearInterval(timer))
}, { immediate: true })

onMounted(() => {
  opener = document.activeElement as HTMLElement | null
  refresh.value?.focus?.()
  void loadWork()
})
watch(() => props.modal, modal => {
  if (modal && !panel.value?.contains(document.activeElement)) refresh.value?.focus()
}, { flush: 'post' })

function restoreFocus(): void {
  if (opener?.isConnected && typeof opener.focus === 'function') opener.focus()
  else document.querySelector<HTMLButtonElement>('.work-toggle')?.focus()
}

function close(): void {
  work.open = false
  restoreFocus()
  // A folded sidebar or inert chat cannot receive focus until the shell updates.
  void nextTick(() => {
    if (document.activeElement === document.body && state.view === 'chat') {
      if (opener?.isConnected && !opener.closest('.sidebar') && opener !== document.body) opener.focus()
      else document.querySelector<HTMLElement>('.open-sidebar, .shell:not(.collapsed) .work-toggle')?.focus()
    }
  })
}

onBeforeUnmount(() => {
  if (panel.value?.contains?.(document.activeElement)) restoreFocus()
})
</script>

<template>
  <section ref="panel" class="work-panel" aria-label="Work" :role="modal ? 'dialog' : undefined" :aria-modal="modal || undefined" @keydown="onKey">
    <header class="work-head">
      <button v-if="selected" ref="backButton" class="back" aria-label="Back to agents" @click="back"><Icon name="chevron" :size="15" />Back to agents</button>
      <strong v-else>Work</strong>
      <button ref="refresh" class="icon-btn" aria-label="Refresh work" title="Refresh work" @click="reload"><Icon name="refresh" :size="16" /><span class="sr-only">Refresh</span></button>
      <button v-if="!modal" class="icon-btn" :aria-label="work.wide ? 'Restore panel' : 'Expand panel'" :title="work.wide ? 'Restore panel' : 'Expand panel'" @click="work.wide = !work.wide"><Icon :name="work.wide ? 'shrink' : 'expand'" :size="18" /></button>
      <button class="icon-btn" aria-label="Close work" title="Close work" @click="close"><Icon name="close" :size="16" /></button>
    </header>
    <AgentThread v-if="selected" :key="selected.id" ref="thread" :item="selected" :parent="title(selected.conversation_id ?? '')" :now="now" />
    <template v-else>
      <nav class="work-tabs" aria-label="Work views">
        <button :aria-pressed="!showOther" @click="choose('agents')">Agents <span>{{ agents.length }}</span></button>
        <button :aria-pressed="showOther" @click="choose('other')">Other work <span>{{ otherCount }}</span></button>
      </nav>
      <div v-if="showOther" class="work-scroll">
        <WorkList sections :kinds="['task', 'loop', 'workflow', 'process', 'schedule']" empty-text="No other work is listed." />
      </div>
      <template v-else>
        <div class="work-scroll">
          <p class="sr-only agent-announcement" role="status" aria-atomic="true">{{ announcement }}</p>
          <p v-if="work.error" :class="work.unavailable ? 'capability-unavailable' : 'warn'" :role="work.unavailable ? 'status' : 'alert'">{{ work.error }}</p>
          <button v-if="work.turn" class="turn-filter" @click="work.turn = ''">This turn · Show all agents <Icon name="close" :size="12" /></button>
          <p v-if="!work.error && !groups.length" class="work-empty">{{ work.loaded ? (work.turn ? 'No agents retained for this turn.' : 'No work from agents yet. When an agent starts, its thread will appear here.') : 'Loading agents…' }}</p>
          <div v-for="group in groups" :key="group.cid" class="agent-group">
            <button class="group-head" :aria-expanded="!closed.has(group.cid)" @click="closed.has(group.cid) ? closed.delete(group.cid) : closed.add(group.cid)">
              <Icon name="chevron" :size="14" /><span>{{ title(group.cid) || 'Parent chat unavailable' }}</span>
              <small v-if="group.cid === state.activeId" class="current">This chat</small>
              <small v-else>{{ group.agents.length }} {{ group.agents.length === 1 ? 'agent' : 'agents' }}</small>
            </button>
            <template v-if="!closed.has(group.cid)">
              <button v-for="item of group.agents" :key="item.id" class="agent-row" :data-agent="item.id" @click="work.selected = item.id">
                <AgentMark :title="item.title" />
                <span class="agent-summary">
                  <span class="agent-title"><strong>{{ item.title }}</strong><time>{{ elapsed(item, now) }}</time><Icon name="chevron" :size="13" /></span>
                  <span v-if="preview(item)" class="agent-description">{{ preview(item) }}</span>
                  <span class="agent-stats"><span :class="['agent-state', { active: isActive(item), done: status(item, now) === 'Finished', attention: status(item, now) === 'Needs attention' }]">
                    <i v-if="isActive(item)" class="agent-spin" /><Icon v-else :name="status(item, now) === 'Finished' ? 'check' : 'info'" :size="14" />{{ status(item, now) }}
                  </span><span v-if="typeof metadata(item).tool_count === 'number'">· &nbsp;{{ metadata(item).tool_count }} tool {{ metadata(item).tool_count === 1 ? 'call' : 'calls' }}</span></span>
                  <span class="sr-only"> · Inspect agent</span>
                </span>
              </button>
            </template>
          </div>
        </div>
        <footer><Icon name="info" :size="15" /> Agent threads stay in Work, not in your chat list.</footer>
      </template>
    </template>
  </section>
</template>

<style scoped>
.work-panel { display: flex; flex-direction: column; font-size: 14px; --pad: clamp(14px, 1.5vw, 24px); background: color-mix(in srgb, var(--side) 72%, var(--bg)) !important; }
.work-head, .work-tabs, .work-tabs button, .back, .group-head, .agent-title, .agent-state, .agent-stats, .turn-filter, footer { display: flex; align-items: center; gap: 7px; }
.work-head { padding: 12px 14px 12px var(--pad); min-height: 60px; gap: 4px; }
.work-head strong, .back { margin-right: auto; font-size: 18px; font-weight: 600; }
button:where(:not(.icon-btn)) { background: transparent; padding: 0; border: 0; }
.work-head .back { font-size: 14px; padding: 5px 0; }
.back .icon { transform: rotate(180deg); }
.work-tabs { padding: 0 var(--pad); gap: 0 12px; justify-content: space-between; flex-wrap: wrap; border-bottom: 1px solid var(--line); }
.work-tabs button { font-weight: 600; color: var(--muted); position: relative; height: 41px; }
.work-tabs button[aria-pressed=true], .work-tabs button:hover, .group-head:hover { color: var(--fg); }
.work-tabs button[aria-pressed=true]::after { content: ''; position: absolute; inset: auto 0 -1px; border-bottom: 2px solid var(--accent); }
.work-tabs span { display: inline-block; font-size: 11px; padding: 0 6px; background: var(--panel); border-radius: 6px; }
.work-tabs [aria-pressed=true] span, .current, .agent-state.active, .turn-filter, .back:hover { color: var(--accent-text); }
.work-scroll { flex: 1; min-height: 0; overflow: auto; overscroll-behavior: contain; padding: 6px var(--pad) 14px; }
.work-panel .turn-filter { margin-top: 12px; font-size: 13px; }
.work-empty { padding-top: 24px; line-height: 1.65; }
.agent-group { margin: 15px 0 20px; }
.work-panel .group-head { padding: 6px 0; width: 100%; color: var(--muted); text-align: left; font-weight: 500; font-size: 13px; }
.group-head[aria-expanded=true] .icon { transform: rotate(90deg); }
.group-head span, .agent-title strong { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.group-head small { font-size: 11px; }
.work-panel .agent-row { display: flex; gap: 13px; align-items: flex-start; text-align: left; width: 100%; padding: 16px 0; position: relative; }
.agent-row + .agent-row::after { content: ''; position: absolute; inset: 0 0 auto 49px; border-top: 1px solid var(--line); }
.agent-row:hover::before { content: ''; position: absolute; inset: 0 -10px; background: var(--over); border-radius: 12px; }
.agent-summary { flex: 1; min-width: 0; }
.agent-title { color: var(--muted); font-size: 12px; }
.agent-title strong { font-size: 15px; font-weight: 600; color: var(--fg); }
.agent-description { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; overflow-wrap: anywhere; font-size: 13px; margin-top: 2px; }
.agent-stats { gap: 9px; color: var(--muted); font-size: 12px; margin-top: 6px; }
.agent-state.done { color: var(--ok); }
.agent-state.attention { color: var(--warn); }
footer { color: var(--muted); border-top: 1px solid var(--line); font-size: 12px; padding: 13px var(--pad); }
@media(max-height: 620px) { footer { display: none; } .work-head { padding-block: 4px; min-height: 40px; } }
</style>
<style>
.agent-spin { display: inline-block; width: 12px; height: 12px; border: 2px solid currentColor; border-right-color: transparent; border-radius: 50%; animation: agent-spin 1.2s linear infinite; }
@keyframes agent-spin { to { transform: rotate(360deg); } }
@media(prefers-reduced-motion: reduce) { .agent-spin { animation: none; } }
</style>
