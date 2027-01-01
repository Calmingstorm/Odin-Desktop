<script setup lang="ts">
import { computed, ref } from 'vue'
import { COMMANDS } from '../commands'
import { basis, count, percent, share } from '../format'
import { setAppearance, state } from '../store'
import { status } from '../stores/status'
import HeaderPopover from './HeaderPopover.vue'
import Icon from './Icon.vue'
import StatusBar from './StatusBar.vue'

// Usage and status are separate reads. A refused status read doesn't invalidate the current usage result.
const current = computed(() => state.app.link === 'ready' && status.epoch === state.recoveryEpoch)
const usage = computed(() => (current.value ? status.usage : null))
const tokenBreakdown = computed(() => [
  { label: 'Input', reading: usage.value?.input_tokens },
  { label: 'Output', reading: usage.value?.output_tokens }
].flatMap(({ label, reading }) => reading && reading.kind !== 'unknown' && reading.value != null
  ? [{ label, count: count(reading), detail: `${reading.value.toLocaleString()} tokens · ${basis(reading)}` }] : []))
const context = computed(() => (usage.value?.context ? share(usage.value.context.used, usage.value.context.budget) : null))
// Some cores pad a single reported window with an empty primary/secondary slot.
// A duration, reset or reading (including zero) is evidence of a real window.
const limits = computed(() => (usage.value?.quota ?? []).filter((q) =>
  !/^(?:primary|secondary)(?:[ _-]+(?:limit|window))?$/i.test(q.window.trim()) || !!q.resets_at ||
  (q.used_percent.kind !== 'unknown' && q.used_percent.value !== null)
).map((q) => {
  const { kind, value } = q.used_percent
  const left = kind === 'unknown' || value === null ? null : Math.max(0, Math.min(100, 100 - value))
  return { ...q, window: windowLabel(q.window), left, label: left === null ? 'Unknown' : `${percent({ kind, value: left })} left` }
}))
const quota = computed(() => limits.value.find(q => q.left !== null) ?? limits.value[0])
const usageMessage = computed(() => {
  if (state.app.link !== 'ready') return 'Usage requires a connection to Odin.'
  return (current.value && status.usageError) || 'Waiting for usage data…'
})
const themeLabel = computed(() => state.dark ? 'Switch to light theme' : 'Switch to dark theme')
const savingTheme = ref(false)

function windowLabel(window: string): string {
  const minutes = Number(/^(\d+)m$/.exec(window)?.[1])
  if (minutes === 10080 || /^(week|weekly|7d|168h)$/i.test(window)) return 'Weekly limit'
  if (minutes > 0 && minutes % 1440 === 0) return `${minutes / 1440}-day limit`
  if (minutes > 0 && minutes % 60 === 0) return `${minutes / 60}-hour limit`
  return window
}

// Real Codex windows carry Unix seconds; other cores send ISO dates.
function localReset(value: string | number): string {
  const date = new Date(typeof value === 'number' ? value * 1000 : value)
  return Number.isFinite(date.getTime()) ? date.toLocaleString() : 'unknown'
}

function report(close: () => void): void {
  close()
  void COMMANDS.find((c) => c.name === 'usage')?.run('')
}

async function toggleTheme(): Promise<void> {
  if (savingTheme.value) return
  const choice = state.dark ? 'light' : 'dark'
  savingTheme.value = true
  try {
    await setAppearance(choice)
    if (state.appearance !== choice) state.notice = 'Could not save the theme.'
  } catch {
    state.notice = 'Could not save the theme.'
  } finally {
    savingTheme.value = false
  }
}
</script>

<template>
  <div class="chat-status">
    <StatusBar />
    <HeaderPopover id="usage-details" class="chat-context" heading="Codex usage" close-label="Close usage details"
      aria-label="Codex usage" :title="quota ? `Codex usage · ${quota.account} · ${quota.window}: ${quota.label}` : 'Codex usage'">
      <template #trigger>
        <svg v-if="quota && quota.left !== null" class="meter" width="17" height="17" viewBox="0 0 24 24" fill="none" aria-hidden="true">
          <circle cx="12" cy="12" r="9" stroke="var(--rim)" />
          <circle cx="12" cy="12" r="9" pathLength="100" :stroke-dasharray="`${quota.left} 100`" />
        </svg>
        <svg v-else width="17" height="17" viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" aria-hidden="true">
          <path d="M3 15V9M9 15V3M15 15V6" />
        </svg>
        <span class="usage-label">Codex usage</span>
      </template>
      <template #default="{ close }">
        <template v-if="usage">
          <h3>Account limits</h3>
          <p v-if="!limits.length">No quota reported.</p>
          <div v-for="(q, index) in limits" :key="index" class="quota">
            <div class="pair"><span>{{ q.account }} · {{ q.window }}</span><strong>{{ q.label }}</strong></div>
            <div v-if="q.left !== null" class="track" aria-hidden="true"><span :style="{ width: `${q.left}%` }"></span></div>
            <p>
              <template v-if="q.left !== null">{{ percent(q.used_percent) }} used · </template>{{ basis(q.used_percent) }}
              <template v-if="q.resets_at != null"> · resets {{ localReset(q.resets_at) }}</template>
            </p>
          </div>
          <div v-if="usage.tokens.value != null || tokenBreakdown.length" class="usage-section">
            <div class="pair"><h3>Token usage</h3><span>Profile · {{ usage.period }}</span></div>
            <div v-if="usage.tokens.value != null" class="total" :title="usage.tokens.value.toLocaleString()">{{ count(usage.tokens) }} <span>tokens · {{ basis(usage.tokens) }}</span></div>
            <div v-if="tokenBreakdown.length" class="token-split">
              <span v-for="item in tokenBreakdown" :key="item.label" :title="item.detail">{{ item.label }} <strong>{{ item.count }}</strong></span>
            </div>
          </div>
          <div v-if="context?.value != null" class="usage-section">
            <div class="pair"><h3>Context</h3><strong>{{ percent(context) }}</strong></div>
            <p>{{ count(usage.context.used) }} of {{ count(usage.context.budget) }} tokens · {{ basis(context) }}</p>
          </div>
        </template>
        <p v-else role="status">{{ usageMessage }}</p>
        <div class="report-actions">
          <button type="button" @click="report(close)">Full /usage report</button>
        </div>
      </template>
    </HeaderPopover>
    <button type="button" class="theme-toggle" :aria-label="themeLabel" :title="themeLabel" :aria-busy="savingTheme" @click="toggleTheme">
      <Icon :name="state.dark ? 'sun' : 'moon'" :size="19" />
    </button>
  </div>
</template>

<style scoped>
.chat-status {
  display: flex; align-items: center; flex-wrap: nowrap; justify-content: flex-end;
  gap: 6px; min-width: 0; margin-left: auto; -webkit-app-region: no-drag;
}
.chat-status :deep(.chat-context) { color: var(--fg); border-color: var(--line); font-size: 13px; font-weight: 500; }
.chat-status :deep(.chat-context:hover), .chat-status :deep(.chat-context[aria-expanded=true]) { border-color: var(--rim); }
.meter { transform: rotate(-90deg); stroke: var(--accent); stroke-width: 3.3; }
.theme-toggle {
  display: grid; place-items: center; width: 34px; height: 34px; flex: none;
  background: transparent; color: var(--muted); border: 0; border-radius: 9px;
}
.theme-toggle:hover { color: var(--fg); background: var(--over); }
h3, p { margin: 0; font-size: 13px; }
p, .total span { margin-top: 4px; font-size: 12px; color: var(--muted); font-weight: 400; }
h3, strong, .total { font-weight: 600; }
.quota { margin-top: 11px; }
.pair { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; }
.pair strong { flex: none; }
.track { height: 6px; margin: 6px 0; border-radius: 4px; background: var(--line); }
.track span { display: block; height: 100%; background: var(--accent); border-radius: inherit; }
.usage-section { margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--line); }
.total { font-size: 22px; font-variant-numeric: tabular-nums; }
.token-split { display: flex; flex-wrap: wrap; gap: 5px 18px; margin-top: 6px; color: var(--muted); font-size: 13px; font-variant-numeric: tabular-nums; }
.token-split strong { margin-left: 3px; color: var(--fg); }
@media (max-width: 760px) {
  .chat-status { gap: 3px; }
  .chat-status :deep(.chat-context) { padding-inline: 8px; gap: 6px; font-size: 12px; }
}
@media (max-width: 600px) {
  .usage-label { display: none; }
}
</style>
