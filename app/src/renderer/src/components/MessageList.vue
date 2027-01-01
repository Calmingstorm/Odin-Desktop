<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { acknowledgeEffects, effectAcknowledgement, backToLatest, chatUnavailable, loadFailure, loadOlder, resumeTarget, retry, select, state, steersFor, type SteerLine } from '../store'
import { useStoppingLabel } from '../stopping-label'
import { retryLabel, useRetryClock } from '../retry-wait'
import { unavailableText } from '../capability'
import { chatAnnouncement, type ChatAnnouncementState } from '../chat-announcements'
import { chatTimeline } from '../chat-timeline'
import { workingCaption } from '../activity-preferences'
import WelcomeMark from './WelcomeMark.vue'
import { assistantName } from '../assistant-name'
import { dayLabel, sameDay } from '../format'
import { loadDisplayProfile, pictureFailed, userName, userPicture } from '../stores/display-profile'
import { loadPersonality } from '../stores/state'
import Message from './Message.vue'
import ResumeBanner from './ResumeBanner.vue'
import ToolActivity from './ToolActivity.vue'
import AgentShortcut from './AgentShortcut.vue'
import { turnOf } from '../agents'
import { work } from '../stores/work'
import type { WorkItem } from '../../../shared/api'
import Icon from './Icon.vue'

const scroller = ref<HTMLElement | null>(null)
const content = ref<HTMLElement | null>(null)
const view = computed(() => (state.activeId ? state.views[state.activeId] : undefined))
const messages = computed(() => view.value?.messages ?? [])
const running = computed(() => view.value?.running ?? null)
// A little flavour per turn, not a claim about progress. Stable on reconnect.
const caption = computed(() => workingCaption(running.value?.request_id ?? ''))
const queuedCount = computed(() => view.value?.queued.length ?? 0)
const pending = computed(() => state.pending.filter((p) => p.conversation_id === state.activeId))
const loadError = computed(() => loadFailure())
const conversation = computed(() => state.conversations.find((c) => c.id === state.activeId) ?? null)
/** A window around a search hit outside the loaded history; the live view underneath stays as it was. */
const jump = computed(() => (state.jump && state.jump.conversationId === state.activeId ? state.jump : null))
const steers = computed(() =>
  running.value && state.activeId ? steersFor(state.activeId, running.value.request_id, running.value.generation) : []
)
const { stopping, label: stoppingLabel } = useStoppingLabel()
const retryAt = computed(() => stopping.value ? null : running.value?.retry_at)
const remaining = useRetryClock(() => [retryAt.value])
const retrySeconds = computed(() => remaining(retryAt.value))
const shown = computed(() => jump.value?.items ?? messages.value)
const timeline = computed(() => jump.value ? chatTimeline(shown.value, jump.value)
  : chatTimeline(shown.value, view.value ?? {}, running.value?.request_id, steers.value))
// Anchor once per visible turn, above the first tool group or assistant reply.
// Live requests can acquire an agent before either exists.
const agentTurns = computed(() => {
  const turns = new Map<string, WorkItem[]>()
  const anchors = new Map<string, string>()
  if (!jump.value) for (const item of work.items) {
    if (item.kind !== 'agent' || item.conversation_id !== state.activeId) continue
    const turn = turnOf(item)
    if (!turn) continue
    if (!turns.has(turn)) turns.set(turn, [])
    turns.get(turn)!.push(item)
  }
  const anchored = new Set<string>()
  for (const row of timeline.value) {
    const id = row.kind === 'activity' ? row.requestId : row.kind === 'message' && row.message.role === 'assistant' ? row.message.request_id : null
    if (id && turns.has(id) && !anchored.has(id)) { anchored.add(id); anchors.set(row.key, id) }
  }
  const live = running.value?.request_id
  if (live && turns.has(live) && !anchored.has(live)) anchors.set('live', live)
  return { turns, anchors }
})
/** Stop receipts belong only to the running binding, not to the chat transcript. */
const controlReceipts = computed(() => {
  const v = view.value
  if (!v?.running) return []
  const receipts = new Map(Object.values(v.controls).map((c) => [c.control_command_id, c]))
  for (const local of state.controls.filter((c) => c.conversation_id === state.activeId)) {
    if (!receipts.has(local.control_command_id)) receipts.set(local.control_command_id, local)
  }
  return [...receipts.values()].filter((c) =>
    c.kind === 'stop' && c.request_id === v.running?.request_id && c.generation === v.running?.generation
  ).slice(-20)
})

const stopText = (name = assistantName()): Record<string, string> => ({
  sending: 'sending…',
  'awaiting-receipt': 'sent, waiting for confirmation',
  unknown: 'outcome unknown; it will not be sent again',
  requested: 'requested; waiting for the task to stop',
  confirmed: `confirmed by ${name}`,
  not_running: 'not used: the task was not running',
  stale_binding: 'not used: the request binding changed',
  'not-delivered': 'not delivered'
})
const announcement = ref('')
const historyPaging = ref(false)
const olderUsed = ref(false)
const taskState = computed<ChatAnnouncementState>(() => {
  const last = view.value?.recent.at(-1)
  return {
    running: running.value ? `${running.value.request_id}:${running.value.generation}` : null,
    retrySeconds: retrySeconds.value,
    stopping: stopping.value,
    terminal: last ? `${last.request_id}:${last.generation}:${last.outcome}` : null,
    outcome: last?.outcome ?? null,
    queued: queuedCount.value,
    consumed: steers.value.filter((s) => s.status === 'consumed').map((s) => s.control_command_id),
    steerQueued: steers.value.filter((s) => s.status === 'queued').map((s) => s.control_command_id),
    unknown: [
      ...pending.value.filter((p) => p.status === 'unknown').map((p) => p.client_submission_id),
      ...steers.value.filter((s) => s.status === 'unknown').map((s) => s.control_command_id),
      ...(view.value?.unresolved ?? []).map((o) => `${o.request_id}:${o.generation}`),
      ...state.controls.filter((c) => c.conversation_id === state.activeId && c.status === 'unknown').map((c) => c.control_command_id)
    ]
  }
})
let lastConversation: string | null = null
watch(() => state.activeId, () => { olderUsed.value = false })
watch(taskState, (next, previous) => {
  const sameConversation = lastConversation === state.activeId
  const line = chatAnnouncement(sameConversation ? previous : undefined, next)
  if (line || !sameConversation) announcement.value = line
  lastConversation = state.activeId
}, { immediate: true })

const OUTCOME_TEXT: Record<string, string> = {
  failed: 'The task failed.',
  cancelled: 'The task was stopped.',
  interrupted: 'The task was interrupted.',
  suspended: 'The task is suspended and can be resumed.'
}

/** The last task's outcome when it didn't simply complete. A task that can resume shows the resume banner instead. */
const outcomeLine = computed(() => {
  const v = view.value
  const last = v?.recent[v.recent.length - 1]
  if (!v || !last || v.running || last.outcome === 'completed' || resumeTarget(v)) return ''
  if (last.outcome === 'cancelled' && v.messages.some((m) => m.role === 'assistant' && m.request_id === last.request_id)) return ''
  return OUTCOME_TEXT[last.outcome] ?? `The task ended: ${last.outcome}.`
})

/** Every task whose unknown effects aren't reconciled yet, however long ago it ran. */
const unresolvedLines = computed(() =>
  (view.value?.unresolved ?? []).map((outcome) => {
    const acknowledgement = state.activeId ? effectAcknowledgement(state.activeId, outcome) : undefined
    return {
      key: `${outcome.request_id}:${outcome.generation}`, outcome, conversationId: state.activeId,
      text: `${dayLabel(outcome.at)}, ${time(outcome.at)} · ${outcome.unknown_effects} unconfirmed action${outcome.unknown_effects === 1 ? '' : 's'}`,
      busy: Boolean(acknowledgement && acknowledgement.status !== 'failed'),
      label: acknowledgement?.status === 'sending' ? 'Dismissing…' : acknowledgement && acknowledgement.status !== 'failed' ? 'Waiting for confirmation' : 'Dismiss',
      error: acknowledgement?.error
    }
  })
)

const historyRows = computed(() => [null, ...timeline.value])
// Anchor each notice once, just after the last visible row for that request. Older,
// paged-out requests go together at the history boundary, not under every new reply.
const reviews = computed(() => {
  const groups = new Map<number, { count: number; lines: typeof unresolvedLines.value }>()
  if (jump.value || !unresolvedLines.value.length) return groups
  const positions = new Map<string, number>()
  timeline.value.forEach((row, i) => {
    const id = row.kind === 'message' ? row.message.request_id : row.kind === 'activity' ? row.requestId : null
    if (id) positions.set(id, i)
  })
  for (const line of unresolvedLines.value) {
    const i = positions.get(line.outcome.request_id) ?? -1
    const group = groups.get(i) ?? { count: 0, lines: [] as typeof unresolvedLines.value }
    group.count += line.outcome.unknown_effects
    group.lines.push(line)
    groups.set(i, group)
  }
  return groups
})
const steerText: Record<string, string> = {
  sending: 'sending…',
  'awaiting-receipt': 'sent, waiting for confirmation',
  unknown: 'outcome unknown; it will not be sent again',
  queued: 'Waiting for the next checkpoint',
  closed: 'not used: the task ended first',
  stale_binding: 'not used: a different task was running',
  'not-delivered': 'not delivered'
}

function steerState(item: SteerLine): string {
  const text = steerText[item.status] ?? item.status
  return item.detail ? `${text}: ${item.detail}` : text
}

/** The scroll to the end in progress. A newer one, a search result coming into view, or the list going away ends it. */
let scrollRun = 0
// Bottom-following is reader intent, not a fresh distance check after an image has already grown.
let pinned = true
let readerScrolling = false
let contentObserver: ResizeObserver | null = null

// scrollTop can be fractional; the two height measurements are rounded.
function atEnd(el: HTMLElement): boolean {
  return el.scrollHeight - el.clientHeight - el.scrollTop <= 1
}

function takeScroll(): void {
  scrollRun += 1
  // Cancel pending placements without unpinning for clicks or a downward
  // wheel at the bottom. Neither necessarily produces a scroll event.
  readerScrolling = true
}

function onWheel(event: WheelEvent): void {
  if (!event.deltaY || event.ctrlKey) return
  takeScroll()
  // The wheel event can precede the first native scroll frame. Don't let a
  // simultaneous resize steal that gesture, even if it's a tiny trackpad delta.
  const el = scroller.value
  const nested = (event.target as Element)?.closest?.('pre, textarea, [role="region"]')
  if (event.deltaY < 0 && !event.shiftKey && el && el.scrollTop > 0 && !nested?.scrollTop) {
    pinned = false
  }
}

function inspectHistory(event: MouseEvent): void {
  // Expanding a disclosure is a request to read *here*, not to see the last
  // line of a potentially very long tool result. Copy and other clicks still follow.
  const target = (event.target as Element)?.closest?.('.tools [aria-expanded], .effect-review > summary')
  if (!target || !scroller.value) return
  takeScroll()
  pinned = false
  const run = scrollRun
  requestAnimationFrame(() => {
    if (run === scrollRun && scroller.value && !state.highlightId && !jump.value) pinned = atEnd(scroller.value)
  })
}

function onHistoryKey(event: KeyboardEvent): void {
  if ((event.target as Element)?.closest?.('pre, textarea, input, [role="region"]')) return
  if (event.key === 'End') {
    // End at an already settled bottom produces no scroll event, but still means follow the latest.
    void scrollToEnd()
  } else if (['Home', 'PageUp', 'PageDown', 'ArrowUp', 'ArrowDown', ' '].includes(event.key)) {
    takeScroll()
    if (['Home', 'PageUp', 'ArrowUp'].includes(event.key) && scroller.value?.scrollTop) pinned = false
  }
}

function onScroll(): void {
  const el = scroller.value
  if (!el || !readerScrolling) return
  // Browser layout/clamping scroll events are not reader intent. Only input can relinquish the pin.
  scrollRun += 1
  pinned = atEnd(el)
}

function onScrollEnd(): void { readerScrolling = false }

function canFollow(): boolean {
  return pinned && !state.highlightId && !jump.value && !historyPaging.value
}

// The chat names the assistant after the active personality. A failed read keeps the default name.
// Names and pictures load with the chat itself, so an empty chat's pending message shows them too.
onMounted(() => { loadPersonality().catch(() => undefined); void loadDisplayProfile() })

onMounted(() => {
  if (typeof ResizeObserver === 'undefined') return
  contentObserver = new ResizeObserver(() => {
    // Image decoding, report cards and late fonts. Never write an unchanged
    // scrollTop: even a no-op assignment can interrupt native wheel momentum.
    if (canFollow() && scroller.value && !atEnd(scroller.value)) void scrollToEnd()
  })
  if (content.value) contentObserver.observe(content.value)
  if (scroller.value) contentObserver.observe(scroller.value)
})

/** Follow initial layout until it settles. A reader gesture cancels pending frames. */
async function scrollToEnd(): Promise<void> {
  const run = ++scrollRun
  pinned = true
  readerScrolling = false
  await nextTick()
  const el = scroller.value
  if (!el) return
  let height = -1
  let steady = 0
  for (let frame = 0; frame < 60 && run === scrollRun; frame++) {
    if (!atEnd(el)) el.scrollTop = el.scrollHeight
    await new Promise((resolve) => requestAnimationFrame(() => resolve(undefined)))
    if (run !== scrollRun) return
    steady = atEnd(el) && el.scrollHeight === height ? steady + 1 : 0
    if (steady >= 3) return
    height = el.scrollHeight
  }
}

watch(
  () => [messages.value.length, pending.value.length, running.value?.request_id, steers.value.length, state.activeId],
  (next, previous) => {
    const el = scroller.value
    const switched = next[4] !== previous?.[4]
    const focusedHistory = Boolean(el?.contains?.(document.activeElement))
    if (!state.highlightId && !historyPaging.value && (switched || (canFollow() && !focusedHistory && (!el || atEnd(el))))) void scrollToEnd()
  }
)

// Back to the latest messages, from a search window or a notification: scroll there once they are on screen.
watch(
  () => state.latestScroll,
  () => void scrollToEnd()
)

watch(
  () => [state.highlightId, jump.value?.messageId],
  async () => {
    if (!state.highlightId) return
    pinned = false
    readerScrolling = false // search placement is not a reader scroll and must finish settling
    const run = ++scrollRun // the search result owns the view now
    await nextTick()
    const id = state.highlightId
    if (!id) return
    const target = document.getElementById(`m-${id}`)
    const view = scroller.value
    if (!target) return
    const tall = (): boolean => Boolean(view && 'offsetHeight' in target && target.offsetHeight > view.clientHeight)
    // A message taller than the view opens at its start, where reading begins; centring it would land mid-message.
    let start = tall()
    const place = (): void => target.scrollIntoView({ block: start ? 'start' : 'center' })
    place()
    if (!view || !('isConnected' in target)) return
    // Allow late layout (images, fonts, a newly opened disclosure) to settle without overriding reader input.
    const offset = (): number | null => typeof target.getBoundingClientRect === 'function' && typeof view.getBoundingClientRect === 'function'
      ? target.getBoundingClientRect().top - view.getBoundingClientRect().top
      : null
    let placed = offset()
    let steady = 0
    for (let frame = 0; frame < 60 && steady < 3; frame++) {
      await new Promise((resolve) => requestAnimationFrame(() => resolve(undefined)))
      if (run !== scrollRun || state.highlightId !== id || !target.isConnected) return
      const grew = !start && tall()
      const at = offset()
      if (!grew) {
        if (placed === null || at === null) return // nothing to measure: the placement stands
        if (Math.abs(at - placed) <= 1) {
          steady += 1
          continue
        }
      }
      start ||= grew
      steady = 0
      place()
      placed = offset()
    }
  }
)

onBeforeUnmount(() => {
  scrollRun += 1
  contentObserver?.disconnect()
})

function time(iso: string): string {
  return new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}

/** A day heading goes before the first shown message of each day, so times read in their day. */
function newDay(items: ReadonlyArray<{ created_at: string }>, index: number): boolean {
  return index === 0 || !sameDay(items[index - 1]!.created_at, items[index]!.created_at)
}

async function older(): Promise<void> {
  const id = state.activeId
  const el = scroller.value
  if (!id || !el || !view.value?.hasMore || view.value.loadingOlder || historyPaging.value) return
  scrollRun += 1
  pinned = false
  historyPaging.value = true
  olderUsed.value = true
  // Measure only what was inserted above the old first row. Live replies below
  // it and reader movement during the fetch must not count towards the shift.
  const anchor = content.value?.querySelector?.<HTMLElement>(':scope > :is(.msg, .activity-turn)')
  const offset = () => anchor ? anchor.getBoundingClientRect().top - el.getBoundingClientRect().top + el.scrollTop : el.scrollHeight
  const before = offset()
  try {
    await loadOlder(id)
    await nextTick()
    if (state.activeId === id && scroller.value === el && !jump.value && !state.highlightId && (!anchor || anchor.isConnected)) {
      const shift = offset() - before
      if (shift) el.scrollTop += shift
    }
  } finally { historyPaging.value = false }
}


</script>

<template>
  <p class="chat-announcement" role="status" aria-live="polite" aria-atomic="true">{{ announcement }}</p>
  <section id="conversation-history" ref="scroller" class="message-scroll" :class="{ paging: historyPaging }" tabindex="0" aria-label="Conversation history"
    @scroll.passive="onScroll" @scrollend="onScrollEnd" @wheel.passive="onWheel" @keydown="onHistoryKey" @pointerdown="takeScroll" @click.capture="inspectHistory">
    <div ref="content" class="message-content">
    <p v-if="chatUnavailable()" class="empty" role="status">{{ unavailableText('Chat') }}</p>
    <div v-else-if="!view?.hasData && loadError" class="empty" role="alert">
      <p>Couldn't load from Odin: {{ loadError }}</p>
      <button class="ghost" @click="retry">Retry</button>
    </div>
    <p v-else-if="state.homeDraft && !state.activeId" class="welcome">
      <WelcomeMark />What are we working on?
      <span class="sr-only">Ask {{ assistantName() }} anything.</span>
    </p>
    <p v-else-if="!view?.hasData" class="empty" role="status">{{ state.app.link === 'ready' ? 'Loading…' : 'Connecting to Odin…' }}</p>
    <template v-else>
      <div v-if="jump" class="jump-banner" role="status">
        <span>Showing messages around a search result.</span>
        <button class="ghost" @click="backToLatest">Back to latest</button>
      </div>
      <p v-if="jump?.hasBefore" class="jump-edge">Earlier messages aren't shown here.</p>
      <p v-if="!jump && conversation?.inherited_from" class="inherited">
        A thread continued from “{{ conversation.inherited_from.title }}”. {{ assistantName() }} carries that conversation's context into
        this one.
        <button class="ghost" @click="select(conversation.inherited_from.conversation_id)">Open the original</button>
      </p>
      <p v-if="!jump && view.status === 'loading'" class="history-loading" role="status">Refreshing conversation. The displayed history remains available.</p>
      <div v-if="!jump && (view.hasMore || olderUsed)" class="older">
        <button class="ghost" :aria-disabled="view.loadingOlder || !view.hasMore" :aria-label="view.loadingOlder ? 'Loading… older messages' : view.hasMore ? 'Load older messages' : 'All older messages loaded'" @click="older">
          {{ view.loadingOlder ? 'Loading…' : view.hasMore ? 'Load older messages' : 'All older messages loaded' }}
        </button>
      </div>
      <p v-if="!jump && !timeline.length && !pending.length && !running && !conversation?.inherited_from" class="welcome">
        <WelcomeMark />What are we working on?
        <span class="sr-only">Ask {{ assistantName() }} anything.</span>
      </p>
      <template v-for="(row, index) in historyRows" :key="row?.key ?? 'older-review'">
        <AgentShortcut v-if="row && agentTurns.anchors.has(row.key)" :turn="agentTurns.anchors.get(row.key)!"
          :agents="agentTurns.turns.get(agentTurns.anchors.get(row.key)!)!" />
        <template v-if="row?.kind === 'message'">
          <p v-if="newDay(shown, row.index)" class="day-divider" role="separator" :aria-label="dayLabel(row.message.created_at)"><span>{{ dayLabel(row.message.created_at) }}</span></p>
          <Message :message="row.message" :conversation-id="state.activeId ?? ''" :highlight="row.message.id === state.highlightId"
            :audio="state.audio[row.message.id]" :actions="!jump" />
        </template>
        <article v-else-if="row?.kind === 'steer'" class="msg user steer-message" :class="{ 'awaiting-steer': ['sending', 'awaiting-receipt', 'queued'].includes(row.steer.status) }" aria-label="Steering message">
          <span :class="['avatar', { picture: userPicture() }]" aria-hidden="true">
            <img v-if="userPicture()" class="avatar-picture" :src="userPicture()!" width="36" height="36" alt="" @error="pictureFailed(userPicture()!)" />
            <Icon v-else name="person" :size="18" />
          </span>
          <div class="meta">
            <span class="who">{{ userName() }}</span>
            <time v-if="row.steer.sentAt" :datetime="row.steer.sentAt">{{ time(row.steer.sentAt) }}</time>
            <span v-if="row.steer.status !== 'consumed'" class="steer-state">{{ steerState(row.steer) }}</span>
          </div>
          <div class="body plain steer-text">{{ row.steer.text ?? 'Steer' }}</div>
        </article>
        <div v-else-if="row" class="activity-turn">
          <ToolActivity :entries="row.entries" :items="row.items" :request-id="row.requestId" :conversation-id="state.activeId ?? ''"
            :highlight-id="state.highlightId" :live="row.requestId === running?.request_id" />
        </div>
        <details v-if="reviews.has(index - 1)" :key="`review:${state.activeId}`" class="effect-review">
          <summary>{{ row ? '' : 'Earlier work · ' }}{{ reviews.get(index - 1)?.count }} unconfirmed {{ reviews.get(index - 1)?.count === 1 ? 'action' : 'actions' }}</summary>
          <p>{{ assistantName() }} couldn’t confirm the result. Changes may already have happened. These actions won’t repeat automatically. Check before trying again.</p>
          <div v-for="line in reviews.get(index - 1)?.lines" :key="line.key" class="review-line">
            <span>{{ line.text }}</span>
            <button type="button" class="ghost" :disabled="line.busy" @click="line.conversationId && acknowledgeEffects(line.conversationId, line.outcome)">{{ line.label }}</button>
            <p v-if="line.error" class="notice error" role="status">{{ line.error }}</p>
          </div>
        </details>
      </template>
      <p v-if="jump?.hasAfter" class="jump-edge">Later messages aren't shown here.</p>
      <template v-if="!jump">
      <article v-for="p in pending" :key="p.client_submission_id" class="msg user pending">
        <span :class="['avatar', { picture: userPicture() }]" aria-hidden="true">
          <img v-if="userPicture()" class="avatar-picture" :src="userPicture()!" width="36" height="36" alt="" @error="pictureFailed(userPicture()!)" />
          <Icon v-else name="person" :size="18" />
        </span>
        <div class="meta">
          <span class="who">{{ userName() }}</span>
          <span class="state">{{
            p.status === 'sending' ? 'sending…' : p.status === 'unknown' ? 'outcome unknown; it will not be sent again' : 'sent, waiting for confirmation'
          }}</span>
        </div>
        <div class="body plain">{{ p.text }}</div>
      </article>
      <AgentShortcut v-if="running && agentTurns.anchors.has('live')" :turn="running.request_id" :agents="agentTurns.turns.get(running.request_id)!" />
      <div v-if="running" class="working">
        <div class="working-line">
          <span v-if="retrySeconds" class="retry-wait" role="timer" aria-live="off">{{ retryLabel(retrySeconds) }}</span>
          <template v-else>
            <svg :key="running.request_id" class="orbit" viewBox="0 0 24 24" width="21" height="21" fill="currentColor" aria-hidden="true">
              <path d="M12 5Q12.9 11.1 19 12Q12.9 12.9 12 19Q11.1 12.9 5 12Q11.1 11.1 12 5Z" />
              <g><circle cx="12" cy="2.6" r="1.9"/><circle cx="7.2" cy="3.95" r="1.3" opacity=".62"/><circle cx="3.85" cy="7.4" r=".95" opacity=".32"/><circle cx="12" cy="21.4" r="1.55"/></g>
            </svg>
            <span v-if="stopping">{{ stoppingLabel }}</span>
            <template v-else>
              <span class="sr-only">{{ assistantName() }} is working…</span>
              <span v-if="caption" aria-hidden="true" class="working-caption">{{ caption }}</span>
            </template>
          </template>
          <span v-if="queuedCount" class="queued">{{ queuedCount }} follow-up{{ queuedCount === 1 ? '' : 's' }} queued</span>
        </div>
      </div>
      <p v-if="outcomeLine" class="outcome">{{ outcomeLine }}</p>
      <ul v-if="controlReceipts.length" class="steers control-receipts" aria-label="Control receipts">
        <li v-for="c in controlReceipts" :key="c.control_command_id" class="steer">
          <span class="steer-text">{{ c.kind === 'stop' ? 'Stop' : 'Steer' }}</span>
          <span class="steer-state">{{ stopText()[c.status] ?? c.status }}</span>
        </li>
      </ul>
      <ResumeBanner v-if="state.activeId" :conversation-id="state.activeId" />
      </template>
    </template>
    </div>
  </section>
</template>

<style scoped>
.chat-announcement { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
/* Keep the visible text anchored when an image above it decodes. Only explicit
   prepends do their own adjustment, including when scrollTop is exactly zero. */
.message-scroll.paging, .older, .history-loading { overflow-anchor: none; }
.message-content { display: flow-root; }
.effect-review { color: var(--muted); font-size: 13px; margin: 6px 0 12px; }
.effect-review summary { cursor: pointer; width: fit-content; padding: 4px 0; }
.effect-review summary:hover, .effect-review[open] summary { color: var(--fg); }
.effect-review p { line-height: 1.5; margin: 5px 0; max-width: 62ch; }
.review-line { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.review-line button { font-size: inherit; padding: 4px 8px; }
.msg.user.awaiting-steer > .body {
  background: color-mix(in srgb, var(--bubble) 50%, transparent); color: var(--muted);
  box-shadow: inset 0 0 0 1px var(--rim);
}
.orbit { flex: none; color: var(--accent); }
.working-caption { min-width: 0; overflow-wrap: anywhere; }
.orbit g, .orbit path { transform-origin: 12px 12px; }
@media (prefers-reduced-motion: no-preference) {
  .orbit g { animation: orbit-turn 2.2s cubic-bezier(.44,.22,.52,.78) infinite; }
  .orbit path { animation: glint 2.2s ease-in-out infinite; }
}
@keyframes orbit-turn { to { transform: rotate(360deg); } }
@keyframes glint { 0%, 100% { transform: scale(.75); } 50% { transform: scale(1.05); } }
.retry-wait { color: var(--gold-text); font-variant-numeric: tabular-nums; }
.message-scroll:focus-visible, button:focus-visible { outline: 2px solid var(--accent, #91baff); outline-offset: -3px; }
button[aria-disabled="true"] { opacity: .65; }
</style>
