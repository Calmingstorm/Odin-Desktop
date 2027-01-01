<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { odin } from '../bridge'
import { isBusy, markPreviewsRead, select, state } from '../store'
import { previewLine } from '../../../shared/plain-text'
import Icon from './Icon.vue'

type Preview = { rev: number; epoch: number; through?: string; text: string; attention: boolean; busy: boolean }
const previews = ref<Record<string, Preview>>({})
const limit = ref(5)
const marking = ref(false)
const online = computed(() => state.app.link === 'ready' && state.loaded && !state.recoveryError)
const away = computed(() => online.value ? state.conversations
  .filter(c => !c.archived && c.id !== state.activeId && (c.unread || isBusy(c.id)))
  .sort((a,b) => Number(isBusy(b.id)) - Number(isBusy(a.id)) || Date.parse(b.updated_at) - Date.parse(a.updated_at)) : [])
const rows = computed(() => away.value.slice(0, limit.value).map(c => {
  const cached = previews.value[c.id], busy = isBusy(c.id)
  const preview = cached?.rev === c.rev && cached.epoch === state.recoveryEpoch && cached.busy === busy ? cached : null
  return { c, busy, preview }
}))
// Fetch one small window at a time, never selecting the chat or advancing its read pointer.
let generation = 0
watch(() => JSON.stringify([state.recoveryEpoch, rows.value.map(({ c, busy }) => [c.id, c.rev, busy])]), async () => {
  const mine = ++generation, epoch = state.recoveryEpoch
  for (const { c, preview, busy } of rows.value) {
    if (preview) continue
    const result = await odin.snapshotConversation({ conversation_id: c.id, limit: 3 }).catch(() => null)
    if (mine !== generation) return
    if (!result?.ok || result.result.conversation.rev !== c.rev) continue
    const { messages, recent, unresolved, running, queued } = result.result
    const last = messages.items.at(-1), outcome = recent.at(-1)?.outcome
    const latest = recent.at(-1)
    const attention = !busy && (Boolean(outcome && !['completed', 'cancelled'].includes(outcome)) ||
      unresolved.some(o => o.request_id === latest?.request_id && o.generation === latest?.generation))
    // A queued user prompt may be newer than the running turn. Do not present it as a result.
    const text = busy && !running && queued.length ? 'Queued' : last?.role === 'user' ? '' : last?.text ?? ''
    previews.value[c.id] = { rev: c.rev, through: last?.id, text: previewLine(text), attention, busy, epoch }
  }
}, { immediate: true })
onBeforeUnmount(() => { generation++ })
const seen = computed(() => rows.value.flatMap(({ c, preview }) => c.unread && preview?.through ? [{ id: c.id, through: preview.through }] : []))
async function mark(): Promise<void> {
  marking.value = true
  try { await markPreviewsRead(seen.value) } finally { marking.value = false }
}
function when(value: string): string {
  const date = new Date(value)
  return date.toDateString() === new Date().toDateString() ? date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : date.toLocaleDateString([], { month: 'short', day: 'numeric' })
}
</script>

<template>
  <section v-if="rows.length" class="away" aria-labelledby="away-title">
    <div class="away-head"><h2 id="away-title">While you were away <span>{{ away.length }}</span></h2>
      <button v-if="seen.length" :disabled="marking" @click="mark">{{ seen.length === away.filter(c => c.unread).length ? 'Mark all as read' : 'Mark shown as read' }}</button>
    </div>
    <button v-for="{ c, busy, preview } in rows" :key="c.id" class="away-item" @click="select(c.id)">
      <span class="away-icon" :class="{ busy, attention: preview?.attention }"><span v-if="busy" class="spinner" /><Icon v-else :name="preview?.attention || !preview ? 'info' : 'check'" :size="17" /></span>
      <span class="away-summary"><strong>{{ c.title }}</strong><span>{{ preview?.text || (busy ? 'Work in progress' : 'New activity') }}</span></span>
      <span class="away-status">{{ busy ? 'Active' : preview?.attention ? 'Needs attention' : when(c.updated_at) }}</span><Icon name="chevron" :size="13" />
    </button>
    <button v-if="away.length > limit" class="more-away" @click="limit += 5">Show more</button>
  </section>
</template>

<style scoped>
.away { flex: none; width: min(var(--chat-width, 820px), 100% - 44px); padding: 0 12px; margin: 30px auto 16px; }
button { background: transparent; color: var(--muted); border: none; border-radius: 10px; padding: 6px; font-size: 12px; }
button:hover { background: var(--over); color: var(--fg); }
.away-head, h2, .away-item { display: flex; align-items: center; gap: 8px; }
.away-head { justify-content: space-between; margin-bottom: 6px; }
h2 { color: var(--muted); margin: 0; font-size: 13px; font-weight: 550; }
h2 span { padding: 1px 5px; background: var(--bubble); border-radius: 5px; font-size: 11px; }
.away-item { position: relative; width: 100%; text-align: left; padding: 12px 0; gap: 14px; }
.away-item + .away-item::before { content: ''; position: absolute; inset: 0 0 auto 46px; border-top: 1px solid var(--line); }
.away-icon { display: grid; place-items: center; flex: none; width: 32px; height: 32px; color: var(--ok); }
.busy, .busy ~ .away-status { color: var(--accent); }
.attention, .attention ~ .away-status { color: var(--warn); }
.away-summary { flex: 1; min-width: 0; display: grid; gap: 3px; font-size: 13px; }
.away-summary > * { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
strong { color: var(--fg); font-size: 14px; font-weight: 550; }
@media (max-width: 560px) { .away { width: calc(100% - 20px); } .away-item { gap: 9px; } .away-item > .icon { display: none; } }
</style>
