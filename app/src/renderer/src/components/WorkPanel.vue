<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import WorkList from './WorkList.vue'
import AgentThread from './AgentThread.vue'
import SideChats from './SideChats.vue'
import { chooseSide, MAX_THREADS, sessionFor } from '../stores/side-chats'
import AgentMark from './AgentMark.vue'
import Icon from './Icon.vue'
import { isActive, loadWork, work } from '../stores/work'
import { state } from '../store'
import { description, elapsed, groupsFor, metadata, status } from '../agents'
import { retryLabel } from '../retry-wait'
import { toolLabel } from '../tool-label'
import type { WorkItem } from '../../../shared/api'

const panel = ref<HTMLElement | null>(null)
const refresh = ref<HTMLButtonElement | null>(null)
let opener: HTMLElement | null = null
const backButton = ref<HTMLButtonElement | null>(null)
const thread = ref<InstanceType<typeof AgentThread> | null>(null)
const sideSession = computed(() => work.tab === 'side' && state.activeId && !work.selected ? sessionFor(state.activeId) : null)
const inSide = computed(() => sideSession.value && !sideSession.value.overview)
function backSide(): void {
  if (!sideSession.value) return
  sideSession.value.overview = true
  void nextTick(() => panel.value?.querySelector?.<HTMLButtonElement>('.side-new')?.focus?.())
}
function escape(): void {
  if (selected.value) back()
  else if (inSide.value) backSide()
  else close()
}
const closed = reactive(new Set<string>())
const now = ref(Date.now())
const agents = computed(() => work.items.filter(i => i.kind === 'agent'))
const groups = computed(() => groupsFor(agents.value, state.activeId, work.turn))
const otherCount = computed(() => work.items.length - agents.value.length)
const showOther = computed(() => work.tab === 'other' || (work.tab === 'auto' && !agents.value.length && otherCount.value > 0))
const selected = computed(() => agents.value.find(item => item.id === work.selected))
const title = (cid: string) => state.conversations.find(chat => chat.id === cid)?.title || 'Parent chat unavailable'
const waiting = (item: WorkItem) => Math.max(0, Math.ceil(Number(metadata(item).retry_at || 0) - now.value / 1000))
function preview(item: WorkItem): string {
  if (isActive(item) && waiting(item)) return retryLabel(waiting(item))
  const text = description(item)
  return /^[a-z]+(_[a-z]+)+$/.test(text) ? toolLabel({ tool: text, summary: text }) : text
}
function choose(tab: 'other' | 'agents' | 'side'): void {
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
    if (reading || selected.value || showOther.value || work.tab === 'side') return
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

function restoreFocus(): void {
  if (opener?.isConnected && typeof opener.focus === 'function') opener.focus()
  else document.querySelector<HTMLButtonElement>('.work-toggle')?.focus()
}

function close(): void {
  work.open = false
  restoreFocus()
}

// An inline region, not a modal. Tab may leave it; the rest of chat stays available.
onBeforeUnmount(() => {
  if (panel.value?.contains?.(document.activeElement)) restoreFocus()
})
</script>

<template>
  <section ref="panel" class="work-panel" :class="{ 'chat-open': inSide }" aria-label="Work" @keydown.esc.prevent.stop="escape">
    <header class="work-head">
      <button v-if="selected" ref="backButton" class="back" aria-label="Back to agents" @click="back"><Icon name="chevron" :size="15" />Agents</button>
      <button v-else-if="inSide" class="back" aria-label="Back to side chats" @click="backSide"><Icon name="chevron" :size="15" />Side chats</button>
      <strong v-else>Work</strong>
      <button v-if="inSide && sideSession?.selected && (sideSession.snapshot?.threads.length ?? 0) < MAX_THREADS" class="icon-btn" aria-label="New side chat" title="New side chat" @click="chooseSide(sideSession, '')"><Icon name="compose" :size="18" /></button>
      <button v-if="work.tab !== 'side' || selected" ref="refresh" class="icon-btn" aria-label="Refresh work" title="Refresh work" @click="reload"><Icon name="refresh" :size="16" /><span class="sr-only">Refresh</span></button>
      <button class="icon-btn" :aria-label="work.wide ? 'Restore panel' : 'Expand panel'" :title="work.wide ? 'Restore panel' : 'Expand panel'" @click="work.wide = !work.wide"><Icon :name="work.wide ? 'shrink' : 'expand'" :size="18" /></button>
      <button class="icon-btn" aria-label="Close work" title="Close work" @click="close"><Icon name="close" :size="16" /></button>
    </header>
    <AgentThread v-if="selected" :key="selected.id" ref="thread" :item="selected" :parent="title(selected.conversation_id ?? '')" :now="now" />
    <template v-else>
      <nav v-if="!inSide" class="work-tabs" aria-label="Work views">
        <button :aria-pressed="!showOther && work.tab !== 'side'" @click="choose('agents')">Agents <span>{{ agents.length }}</span></button>
        <button :aria-pressed="work.tab === 'side'" @click="choose('side')">Side chats</button>
        <button :aria-pressed="showOther" @click="choose('other')">Other work <span>{{ otherCount }}</span></button>
      </nav>
      <SideChats v-if="work.tab === 'side'" />
      <div v-else-if="showOther" class="work-scroll">
        <WorkList sections :kinds="['task', 'loop', 'workflow', 'process', 'schedule']" empty-text="No other work is listed." />
      </div>
      <template v-else>
        <div class="work-scroll">
          <p v-if="work.error" :class="work.unavailable ? 'capability-unavailable' : 'warn'" :role="work.unavailable ? 'status' : 'alert'">{{ work.error }}</p>
          <button v-if="work.turn" class="turn-filter" @click="work.turn = ''">This turn · Show all agents <Icon name="close" :size="12" /></button>
          <p v-if="!work.error && !groups.length" class="work-empty">{{ work.loaded ? (work.turn ? 'No agents retained for this turn.' : 'No work from agents yet. When an agent starts, its thread will appear here.') : 'Loading agents…' }}</p>
          <div v-for="group in groups" :key="group.cid" class="agent-group">
            <button class="group-head" :aria-expanded="!closed.has(group.cid)" @click="closed.has(group.cid) ? closed.delete(group.cid) : closed.add(group.cid)">
              <Icon name="chevron" :size="14" /><span>{{ title(group.cid) }}</span>
              <small v-if="group.cid === state.activeId" class="current">This chat</small>
              <small v-else>{{ group.agents.length }} {{ group.agents.length === 1 ? 'agent' : 'agents' }}</small>
            </button>
            <template v-if="!closed.has(group.cid)">
              <button v-for="item of group.agents" :key="item.id" class="agent-row" :data-agent="item.id" :aria-label="`Inspect agent: ${item.title}`" :aria-describedby="`agent-meta-${item.id}`" @click="work.selected = item.id">
                <AgentMark :title="item.title" />
                <span :id="`agent-meta-${item.id}`" class="agent-summary">
                  <span class="agent-title"><strong>{{ item.title }}</strong><time>{{ elapsed(item, now) }}</time><Icon name="chevron" :size="13" /></span>
                  <span v-if="preview(item)" class="agent-description">{{ preview(item) }}</span>
                  <span class="agent-stats"><span :class="['agent-state', { active: isActive(item), done: status(item, now) === 'Finished', attention: status(item, now) === 'Needs attention' }]">
                    <i v-if="isActive(item)" class="agent-spin" /><Icon v-else :name="status(item, now) === 'Finished' ? 'check' : 'info'" :size="14" />{{ status(item, now) }}
                  </span><span v-if="typeof metadata(item).tool_count === 'number'">· &nbsp;{{ metadata(item).tool_count }} tool {{ metadata(item).tool_count === 1 ? 'call' : 'calls' }}</span></span>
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
.work-panel.chat-open { background: var(--bg) !important; font-size: var(--text-base); }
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
