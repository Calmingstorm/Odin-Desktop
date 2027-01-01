<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, useId, watch } from 'vue'
import { odin } from '../bridge'
import type { ToolDetail } from '../../../shared/api'
import type { ToolEntry } from '../store'
import type { ActivityItem } from '../chat-timeline'
import { toolLabel } from '../tool-label'
import { activitySummary, groupActivity, groupLabel, groupStatus, type Run } from '../tool-groups'
import { revealUpdates } from '../activity-preferences'
import { appendPage, type OutputView } from '../tool-output'
import FileCard from './FileCard.vue'
import Message from './Message.vue'

const props = defineProps<{
  entries: ToolEntry[]; items?: ActivityItem[]; requestId?: string; live?: boolean
  conversationId?: string; highlightId?: string | null
}>()
const open = ref(false)
const rows = computed<ActivityItem[]>(() => props.items ?? props.entries.map((call) => ({ kind: 'call', call })))
const groups = computed(() => groupActivity(rows.value))
const updates = computed(() => rows.value.filter((row): row is Extract<ActivityItem, { kind: 'update' }> => row.kind === 'update'))
const summary = computed(() => activitySummary(props.entries, updates.value.length))
const unfolded = reactive(new Set<string>())
function visible(run: Run): boolean {
  // Don't hide an inspected call when its first sibling arrives mid-turn.
  return run.calls.length === 1 || unfolded.has(run.id) || run.calls.some(e => !!expanded[e.invocation_id])
}
function toggleRun(run: Run): void {
  if (!visible(run)) { unfolded.add(run.id); return }
  unfolded.delete(run.id)
  for (const call of run.calls) if (expanded[call.invocation_id]) close(call.invocation_id)
}
const count = computed(() => {
  const calls = props.entries.length, updates = rows.value.length - calls
  return [calls && `${calls} tool call${calls === 1 ? '' : 's'}`, updates && `${updates} update${updates === 1 ? '' : 's'}`].filter(Boolean).join(' · ')
})
const running = computed(() => props.live ? props.entries.filter((e) => !e.outcome).length : 0)
const failed = computed(() => props.entries.filter((e) => e.outcome === 'failure' || e.outcome === 'unknown').length)
// An explicit search jump is the only way to automatically open a disclosure.
watch(() => props.highlightId && rows.value.some((row) => row.kind === 'update' && row.message.id === props.highlightId),
  (match) => { if (match) open.value = true }, { immediate: true })
const uid = useId()
const notice = ref('')

/** Retained output arrives in pages of this many characters. */
const OUTPUT_PAGE = 32_768

interface Expanded {
  loading: boolean
  error: string
  detail: ToolDetail | null
  output: OutputView & { loading: boolean; error: string }
}


/** Details of the tool calls the user opened, by invocation id. Fetched on demand; nothing is ever run again. */
const expanded = reactive<Record<string, Expanded | undefined>>(Object.create(null))
const retries = new Map<string, ReturnType<typeof setTimeout>>()

function close(id: string): void {
  clearTimeout(retries.get(id))
  retries.delete(id)
  delete expanded[id]
}

function reset(): void {
  open.value = false
  unfolded.clear()
  notice.value = ''
  Object.keys(expanded).forEach(close)
}
watch(() => props.requestId, reset)
onBeforeUnmount(reset)

/** A call with no outcome is running while its request runs; once the request has ended, it was stopped. */
function state(entry: ToolEntry): string {
  return entry.outcome ?? (props.live ? 'running' : 'stopped')
}

function mark(entry: ToolEntry): string {
  if (entry.outcome === 'success') return '✓'
  if (entry.outcome === 'failure') return '✕'
  if (entry.outcome === 'unknown') return '?'
  return props.live ? '…' : '–'
}

async function toggle(entry: ToolEntry): Promise<void> {
  const id = entry.invocation_id
  const run = groups.value.find(row => row.kind === 'run' && row.calls.some(call => call.invocation_id === id))
  if (run?.kind === 'run') unfolded.add(run.id)
  if (expanded[id]) return close(id)
  await read(entry)
}

async function read(entry: ToolEntry, attempt = 0): Promise<void> {
  const id = entry.invocation_id
  if (!props.requestId) return
  const wasRunning = state(entry) === 'running'
  const previous = expanded[id]?.detail ?? null
  close(id)
  expanded[id] = { loading: true, error: '', detail: previous, output: { text: '', files: [], next: null, loading: false, error: '', eof: false } }
  const pending = expanded[id]
  let result
  try {
    result = await odin.toolDetail({ request_id: props.requestId, invocation_id: id })
  } catch {
    if (expanded[id] === pending) {
      pending.loading = false
      pending.error = 'Could not reach Odin to read this call.'
    }
    return
  }
  const current = expanded[id]
  if (!current || current !== pending) return
  current.loading = false
  if (result.ok) current.detail = result.result
  // The tool_end audit may arrive just before the saved detail. Never poll a running call,
  // and never retry authorization errors. Only read an open row, never rerun the tool.
  const early = result.ok ? result.result.pending : result.error.code === 'not_found'
  if (early && !wasRunning && props.live && entry.outcome && attempt < 3) {
    current.loading = true
    retries.set(id, setTimeout(() => { if (expanded[id] === current) void read(entry, attempt + 1) }, 100 * 3 ** attempt))
    return
  }
  if (!result.ok && !(early && wasRunning)) current.error = result.error.message
  if (result.ok && early && !wasRunning) current.error = 'No final output has been saved yet.'
  notice.value = early && wasRunning ? `Waiting for ${entry.tool} to finish.`
    : result.ok ? `Details loaded for ${entry.tool}.` : `Couldn't load details for ${entry.tool}.`
}

watch(() => props.entries.map((e) => [e.invocation_id, state(e)] as const), (now, before) => {
  const former = new Map(before)
  for (const [id, status] of now) {
    if (expanded[id] && former.get(id) === 'running' && status !== 'running') {
      const entry = props.entries.find((e) => e.invocation_id === id)
      if (entry) void read(entry)
    }
  }
  for (const id of Object.keys(expanded)) if (!now.some(([key]) => key === id)) close(id)
})

async function more(id: string, tool: string): Promise<void> {
  const current = expanded[id]
  const cursor = current?.output.next ?? current?.detail?.output.cursor
  if (!current || !cursor || current.output.loading || current.output.eof) return
  current.output.loading = true
  let result
  try {
    result = await odin.toolOutput({ cursor, limit: OUTPUT_PAGE })
  } catch {
    if (expanded[id] === current) {
      current.output.loading = false
      current.output.error = 'Could not reach Odin to read this page. Try again.'
    }
    return
  }
  if (expanded[id] !== current) return
  current.output.loading = false
  if (!result.ok) {
    current.output.error = result.error.code === 'expired' ? 'Odin no longer keeps this output.' : result.error.message
    notice.value = `Couldn't load output for ${tool}.`
    return
  }
  current.output.error = ''
  appendPage(current.output, tool, result.result)
  notice.value = current.output.eof ? `All output loaded for ${tool}.` : `Output page loaded for ${tool}.`
}

function json(value: unknown): string {
  return JSON.stringify(value, null, 2) ?? String(value)
}

// Preserve line breaks in scripts, commands and patches. Never render tool data as HTML.
function fields(detail: ToolDetail): [string, string][] {
  const args = detail.arguments
  if (!args || typeof args !== 'object' || Array.isArray(args)) return [['', json(args)]]
  return Object.entries(args).map(([key, value]) => [key, typeof value === 'string' ? value : json(value)])
}

function duration(ms: number): string {
  if (ms < 1000) return `${ms}ms`
  if (ms < 60000) return `${(ms / 1000).toFixed(1)}s`
  return `${Math.floor(ms / 60000)}m ${Math.floor(ms / 1000) % 60}s`
}

function until(iso: string): string {
  return new Date(iso).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}
</script>

<template>
  <div v-if="rows.length" class="tools">
    <p class="tool-announcement" role="status" aria-atomic="true">{{ notice }}</p>
    <button class="tools-toggle" :aria-expanded="open" :aria-controls="open ? `${uid}-calls` : undefined"
      :title="count" :aria-label="`${count}: Tool activity${running ? `, ${running} running` : ''}${failed ? `, ${failed} failed or uncertain` : ''}`" @click="open ? reset() : open = true">
      <span class="disclosure" aria-hidden="true"></span>{{ summary }}
      <span v-if="running" class="active-count">{{ running }} running</span>
      <span v-if="failed" class="uncertain-count">{{ failed }} failed or uncertain</span>
    </button>
    <!-- A manual inspection stays open. Only the automatic live preview folds away. -->
    <div v-if="!open && live && revealUpdates && updates.length" class="live-notes">
      <Message v-for="row in updates" :key="row.message.id" :message="row.message" :conversation-id="conversationId ?? ''" />
    </div>
    <ul v-if="open" :id="`${uid}-calls`" class="tool-list">
      <template v-for="row in groups" :key="row.kind === 'run' ? `c:${row.id}` : `u:${row.message.id}`">
        <li v-if="row.kind === 'update'" class="activity-update">
          <Message :message="row.message" :conversation-id="conversationId ?? ''" :highlight="highlightId === row.message.id" />
        </li>
        <template v-else>
          <li v-if="row.calls.length > 1" class="run-head">
            <button type="button" class="run-toggle" :aria-expanded="visible(row)" @click="toggleRun(row)"
              :title="`${groupLabel(row)} · ${row.calls.length} calls`">
              <span class="disclosure" aria-hidden="true"></span>
              <span class="run-summary">{{ groupLabel(row) }}</span>
              <code>{{ row.tool }}</code>
              <span class="run-count">×{{ row.calls.length }}</span>
              <span class="run-status" :class="{ problems: row.calls.some(e => e.outcome === 'failure' || e.outcome === 'unknown') }">{{ groupStatus(row, !!live) }}</span>
            </button>
          </li>
      <li v-for="e in visible(row) ? row.calls : []" :key="e.invocation_id" :class="['tool', state(e), { grouped: row.calls.length > 1 }]">
        <button
          class="tool-row"
          :aria-expanded="Boolean(expanded[e.invocation_id])"
          :aria-controls="expanded[e.invocation_id] ? `${uid}-${e.invocation_id}` : undefined"
          :disabled="!requestId"
          :title="`${toolLabel(e)} · ${e.tool}${e.target ? ` · ${e.target}` : ''}`"
          @click="toggle(e)"
        >
          <span class="mark" aria-hidden="true">{{ mark(e) }}</span>
          <span class="sr-only">{{ state(e) }}. Show arguments and output. </span>
          <span class="summary">{{ toolLabel(e) }}<span v-if="e.target" class="target"> · {{ e.target }}</span></span>
          <code class="name">{{ e.tool }}</code>
          <span class="dur">{{ e.duration_ms !== undefined ? duration(e.duration_ms) : state(e) === 'running' ? 'Running' : '' }}</span>
          <span class="disclosure" aria-hidden="true"></span>
        </button>
        <div v-if="expanded[e.invocation_id]" :id="`${uid}-${e.invocation_id}`" class="tool-detail">
          <template v-for="x in [expanded[e.invocation_id]!]" :key="e.invocation_id">
            <div class="call-meta"><code>{{ e.tool }}</code> · {{ state(e) }}<template v-if="e.target"> · {{ e.target }}</template><template v-if="e.exit_code !== undefined"> · exit {{ e.exit_code }}</template><template v-if="e.duration_ms !== undefined"> · {{ duration(e.duration_ms) }}</template></div>
            <p v-if="x.loading && !x.detail" class="tool-note">Reading details…</p>
            <p v-if="x.error" class="warn">{{ x.error }} <button class="ghost" @click="read(e)">Retry reading</button></p>
            <template v-if="x.detail">
              <h2>Arguments <span class="tool-note">secrets hidden</span></h2>
              <dl class="tool-args" :aria-label="`Arguments for ${e.tool}`">
                <div v-for="[key, value] in fields(x.detail)" :key="key">
                  <dt>{{ key || 'value' }}</dt><dd><pre tabindex="0" role="region" :aria-label="`${key || 'Value'} for ${e.tool}`">{{ value }}</pre></dd>
                </div>
              </dl>
              <p v-if="!fields(x.detail).length" class="tool-note">No arguments.</p>
              <template v-for="(preview, index) in x.detail.previews" :key="index">
                <h2>
                  {{ preview.label }}
                  <span v-if="preview.truncated" class="tool-note">preview, cut short</span>
                </h2>
                <pre tabindex="0" role="region" :aria-label="`${preview.label} for ${e.tool}`">{{ preview.text || 'No text output.' }}</pre>
              </template>
              <div v-if="x.detail.output.cursor" class="tool-output">
                <h2 v-if="x.output.text || x.output.files.length">Full output</h2>
                <pre v-if="x.output.text" tabindex="0" role="region" :aria-label="`Retained output for ${e.tool}`">{{ x.output.text }}</pre>
                <FileCard v-for="f in x.output.files" :key="f.ref" :artifact="f" />
                <div class="tool-output-line">
                  <button class="ghost" :aria-label="`${x.output.loading ? 'Loading…' : x.output.eof ? 'All output loaded' : x.output.text || x.output.files.length ? 'Load more' : 'Show full output'} for ${e.tool}`" :aria-disabled="x.output.loading || x.output.eof" @click="!x.output.eof && more(e.invocation_id, e.tool)">
                    {{ x.output.loading ? 'Loading…' : x.output.eof ? 'All output loaded' : x.output.text || x.output.files.length ? 'Load more' : 'Show full output' }}
                  </button>
                  <span v-if="x.detail.output.expires_at" class="tool-note">Kept until {{ until(x.detail.output.expires_at) }}</span>
                </div>
                <p v-if="x.output.error" class="warn">{{ x.output.error }}</p>
              </div>
            </template>
            <p v-if="!x.error && (!x.detail || x.detail.pending) && state(e) === 'running'" class="tool-note">Waiting for output. It will appear here when the call finishes.</p>
          </template>
        </div>
      </li>
        </template>
      </template>
    </ul>
  </div>
</template>

<style scoped>
.tools { position: relative; }
.tools-toggle { text-align: left; }
.live-notes { margin: 8px 0 0 4px; }
.run-toggle {
  display: grid; width: 100%; grid-template-columns: 16px minmax(0, 1fr) minmax(0, max-content) auto;
  align-items: center; gap: 2px 10px; text-align: left; font-size: 13.5px; font-weight: 500;
  padding: 8px 10px 8px 6px; border-radius: var(--radius); color: var(--fg); border: none; background: none;
}
.run-toggle:hover { background: var(--over); }
.run-toggle .disclosure { justify-self: center; }
.run-summary, .run-toggle code { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.run-toggle code { font-size: 11.5px; color: var(--muted); max-width: 22ch; }
.run-count { font-size: 12px; font-variant-numeric: tabular-nums; color: var(--muted); }
.run-status { grid-column: 2 / -1; color: var(--accent); font-size: 12px; }
.run-status:empty { display: none; }
.run-status.problems { color: var(--warn); }
.grouped { margin-left: 13px; padding-left: 9px; border-left: 1px solid var(--line); }
@container (max-width: 500px) {
  .run-toggle { gap: 2px 6px; grid-template-columns: 12px minmax(0, 1fr) minmax(0, 30%) auto; padding-inline: 3px; }
  .grouped { margin-left: 6px; padding-left: 4px; }
}
.tool-announcement { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
button:focus-visible { outline: 2px solid var(--accent, #91baff); outline-offset: 3px; }
button[aria-disabled="true"] { opacity: .65; }
</style>
