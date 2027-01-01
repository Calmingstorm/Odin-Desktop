<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { odin } from '../bridge'
import type { Result } from '../../../shared/api'
import { catalogueRows, modelEffortPath, modelOptions, modelProvider, modelSelectionNote, providerEnabled, type ModelRow, type ModelStatus } from '../model-picker'
import Icon from './Icon.vue'
import ProviderMark from './ProviderMark.vue'
import { state } from '../store'
import { loadSettings, saveModelSettings, settings } from '../stores/settings'

const props = defineProps<{ model: { main: string; effort: string; provider: string } }>()
const serving = computed(() => {
  const provider = props.model.provider?.toLowerCase()
  if (provider === 'ollama') return 'ollama' as const
  if (['openai_compatible', 'compat', 'openrouter'].includes(provider)) return 'compat' as const
  if (provider === 'codex' || provider === 'openai_codex') return 'codex' as const
  return modelProvider(props.model.main)
})
const wrapper = ref<HTMLElement | null>(null)
const trigger = ref<HTMLButtonElement | null>(null)
const placement = ref<Record<string, string>>({})
function position(): void {
  if (!open.value || !trigger.value?.getBoundingClientRect) return
  const rect = trigger.value.getBoundingClientRect()
  const above = rect.top >= window.innerHeight - rect.bottom
  const available = above ? rect.top : window.innerHeight - rect.bottom
  placement.value = {
    right: `${Math.min(window.innerWidth - Math.min(330, window.innerWidth - 24) - 12, Math.max(12, window.innerWidth - rect.right))}px`,
    [above ? 'bottom' : 'top']: `${(above ? window.innerHeight - rect.top : rect.bottom) + 6}px`,
    maxHeight: `${Math.max(100, available - 18)}px`
  }
}
onMounted(() => { window.addEventListener?.('resize', position); window.addEventListener?.('scroll', position, true) })
onUnmounted(() => { window.removeEventListener?.('resize', position); window.removeEventListener?.('scroll', position, true) })
const search = ref<HTMLInputElement | null>(null)
const list = ref<HTMLElement | null>(null)
const query = ref('')
const router = ref(false)
const uncertain = ref(false)
const providers = computed(() => ({ codex: 'Codex', compat: router.value ? 'OpenRouter' : 'Compatible', ollama: 'Ollama' }))
const picking = ref(false)
const pickerButton = ref<HTMLButtonElement | null>(null)
const effortSlider = ref<HTMLInputElement | null>(null)
const original = ref('')
const changed = computed(() => original.value !== JSON.stringify([selected.value, effort.value]))
function displayName(value: string): string {
  return (catalogue.value.get(value)?.name?.trim() || value).replace(/^(ollama|compat):/, '') || 'Select model'
}
async function switchPane(showList: boolean): Promise<void> {
  picking.value = showList
  query.value = ''
  await nextTick()
  if (!open.value || picking.value !== showList) return
  if (showList) {
    search.value?.focus?.({ preventScroll: true })
    list.value?.querySelector?.('[aria-pressed=true]')?.scrollIntoView?.({ block: 'nearest' })
  } else pickerButton.value?.focus?.({ preventScroll: true })
}
const open = ref(false), loading = ref(false), busy = ref(false)
const error = ref(''), selected = ref(''), effort = ref('')
const rows = ref<ModelRow[]>([])
const catalogue = computed(() => new Map(rows.value.map(row => [row.ref, row] as const)))
let generation = 0
const fields = computed(() => settings.meta?.fields ?? [])
const options = computed(() => modelOptions(rows.value, fields.value, selected.value))
const choices = computed(() => {
  const words = query.value.toLowerCase().trim().split(/\s+/)
  return options.value.map(option => {
    const provider = modelProvider(option.ref)
    const name = displayName(option.ref)
    const showRef = name !== option.ref && !option.ref.endsWith(':' + name)
    const accessibleName = [name, showRef && option.ref, providers.value[provider]].filter(Boolean).join(' · ')
    return { ...option, provider, name, showRef, accessibleName }
  }).filter(o => words.every(word => `${o.label} ${providers.value[o.provider]}`.toLowerCase().includes(word)))
})
const effortLabels = new Map([['xhigh', 'Extra high'], ['none', 'Off']])
function effortLabel(value: string): string {
  return effortLabels.get(value) ?? value.charAt(0).toUpperCase() + value.slice(1)
}
const mainEffort = computed(() => props.model.effort ? ` · ${effortLabel(props.model.effort)}` : '')
const mainLabel = computed(() => `${displayName(props.model.main)}${mainEffort.value} · Change main model and reasoning effort`)
function browse(event: KeyboardEvent): void {
  // This popup lives inside the composer form. Search must never submit a message.
  if (event.key === 'Enter' && event.target === search.value) event.preventDefault()
  if (event.isComposing || busy.value) return
  if (event.key === 'Enter' && event.target === search.value) {
    const first = choices.value.find(row => !row.disabled)
    if (first) chooseModel(first.ref)
    return
  }
  if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
  event.preventDefault()
  const nodes = Array.from(list.value?.querySelectorAll<HTMLButtonElement>('button:not(:disabled)') ?? [])
  const i = nodes.indexOf(event.target as HTMLButtonElement)
  const next = event.key === 'ArrowDown' ? i + 1 : i < 0 ? nodes.length - 1 : i - 1
  ;(nodes[next] ?? search.value)?.focus()
}
const selectionNote = computed(() => modelSelectionNote(selected.value, rows.value, fields.value))
const effortPath = computed(() => modelEffortPath(selected.value, rows.value))
// Some catalogues return an alphabetized set. Never put High to the left of Low.
// Preserve the given order for provider-specific levels whose meaning we don't know.
const levels = ['none', 'minimal', 'light', 'low', 'medium', 'high', 'xhigh', 'max']
const efforts = computed(() => {
  const values = catalogue.value.get(selected.value)?.effort_capabilities?.values
  if (!values) return null
  const choices = [...new Set(values)]
  return choices.every(v => levels.includes(v)) ? choices.sort((a, b) => levels.indexOf(a) - levels.indexOf(b)) : choices
})
const step = computed(() => efforts.value?.indexOf(effort.value) ?? -1)
const selectedEffort = computed(() => effortPath.value && step.value >= 0 ? effortLabel(effort.value) : '')
const pickerLabel = computed(() => [displayName(selected.value), selectedEffort.value, 'Choose model'].filter(Boolean).join(' · '))
function setStep(index: number): void {
  const choice = efforts.value?.[index]
  if (!choice || busy.value) return
  const replacingButtons = step.value < 0
  effort.value = choice
  error.value = ''
  if (replacingButtons) void nextTick(() => (effortSlider.value ?? pickerButton.value)?.focus?.())
}
const valid = computed(() => !!selected.value && providerEnabled(selected.value, fields.value) && options.value.some((row) => row.ref === selected.value && !row.disabled) && (!effortPath.value || efforts.value?.includes(effort.value) === true))
function close(restore = true): void {
  generation += 1
  open.value = false
  if (restore) trigger.value?.focus?.()
}
async function show(): Promise<void> {
  if (open.value) { close(); return }
  const mine = ++generation, epoch = state.recoveryEpoch, instance = state.app.coreInstanceId
  open.value = true; loading.value = true; error.value = ''; rows.value = []; selected.value = ''; effort.value = ''
  query.value = ''; picking.value = false; original.value = ''; uncertain.value = false
  position()
  try {
    const read = (odin as unknown as { modelsStatus?: (params: Record<string, never>) => Promise<Result<ModelStatus>> }).modelsStatus
    if (!read) { error.value = 'Model choices are unavailable. Update Odin, then try again.'; return }
    const [answer] = await Promise.all([read({}), loadSettings(true)])
    if (mine !== generation || epoch !== state.recoveryEpoch || instance !== state.app.coreInstanceId) return
    if (!answer.ok) { error.value = answer.error.message; return }
    if (settings.error || settings.unavailable || !settings.meta) { error.value = settings.error || 'Saved model settings are unavailable.'; return }
    rows.value = catalogueRows(answer.result)
    router.value = answer.result.openai_compatible?.openrouter_recognized === true
    selected.value = String(fields.value.find((item) => item.path === 'llm_provider.model')?.desired ?? '')
    effort.value = String(fields.value.find((item) => item.path === effortPath.value)?.desired ?? '')
    original.value = JSON.stringify([selected.value, effort.value])
    loading.value = false
    await switchPane(false)
  } catch { if (mine === generation) error.value = 'Model choices could not be read. Close and try again.' }
  finally { if (mine === generation) loading.value = false }
}
function chooseModel(value: string): void {
  selected.value = value
  // Preserve a valid draft effort; otherwise show the saved value for the new provider,
  // never silently replace it with the first effort offered by the catalogue.
  if (!efforts.value?.includes(effort.value)) effort.value = String(fields.value.find((item) => item.path === effortPath.value)?.desired ?? '')
  error.value = ''
  void switchPane(false)
}
async function save(): Promise<void> {
  if (loading.value || busy.value || !valid.value || !changed.value || uncertain.value) return
  const mine = generation
  const params: Record<string, unknown> = { model: selected.value }
  if (effortPath.value) params.reasoning_effort = effort.value
  busy.value = true; error.value = ''
  try {
    const saved = await saveModelSettings('models.main.set', params)
    if (mine !== generation) return
    if (saved) close()
    else {
      uncertain.value = settings.unknownSave
      error.value = (settings.unknownSave ? settings.notice : '') || settings.fields['llm_provider.model']?.message || settings.notice || 'The model change could not be saved. Check and try again.'
    }
  } finally { busy.value = false }
}
function outside(event: PointerEvent): void {
  if (open.value && !wrapper.value?.contains?.(event.target as Node)) close(false)
}
function leave(event: FocusEvent): void {
  if (open.value && event.relatedTarget && !wrapper.value?.contains?.(event.relatedTarget as Node)) close(false)
}
function key(event: KeyboardEvent): void {
  if (open.value && event.key === 'Escape') {
    event.preventDefault(); event.stopPropagation()
    if (picking.value) void switchPane(false)
    else close()
  }
}
onMounted(() => { globalThis.document?.addEventListener?.('pointerdown', outside); globalThis.document?.addEventListener?.('keydown', key) })
onUnmounted(() => { generation += 1; globalThis.document?.removeEventListener?.('pointerdown', outside); globalThis.document?.removeEventListener?.('keydown', key) })
watch(() => [state.recoveryEpoch, state.app.coreInstanceId, state.app.link], () => { if (open.value) close() })
</script>

<template>
  <div ref="wrapper" class="header-model-switcher" @focusout="leave">
    <button ref="trigger" type="button" class="status-item chat-model" :aria-label="mainLabel" aria-haspopup="dialog" :aria-expanded="open" aria-controls="header-model-dialog" :title="`Model and effort, served by ${model.provider}. Change the main model.`" @click="show">
      <ProviderMark :provider="serving" :router="router || model.provider === 'openrouter'" />
      <span class="model-name">{{ displayName(model.main) }}</span><span v-if="mainEffort" class="model-effort">{{ mainEffort }}</span>
    </button>
    <div v-if="open" id="header-model-dialog" class="header-model-popover" :class="{ above: placement.bottom }" :style="placement" role="dialog" aria-label="Main model and reasoning effort" :aria-busy="loading || busy">
      <p v-if="loading" role="status">Loading model choices…</p>
      <template v-else-if="rows.length">
        <button ref="pickerButton" type="button" class="model-heading" :aria-label="pickerLabel" :title="`${selected} · ${providers[modelProvider(selected)]} · All chats`" :aria-expanded="picking" :aria-controls="picking ? 'model-browser' : undefined" :disabled="busy || uncertain" @click="switchPane(!picking)">
          <ProviderMark :provider="modelProvider(selected)" :router="router" />
          <span class="choice-name">{{ displayName(selected) }}</span>
          <span v-if="selectedEffort" class="effort-name">{{ selectedEffort }}</span>
          <Icon name="chevron" :size="16" />
        </button>
        <div v-if="picking" id="model-browser">
        <label class="model-search"><Icon name="search" :size="16" />
          <input ref="search" v-model="query" type="text" placeholder="Find a model or provider" aria-label="Search models" autocomplete="off" :disabled="busy" @keydown="browse" />
        </label>
        <div id="header-model" ref="list" role="group" aria-label="Model" @keydown="browse">
          <button v-for="row in choices" :key="row.ref" type="button" class="model-choice" :value="row.ref" :title="row.label"
            :aria-label="row.accessibleName" :aria-pressed="selected === row.ref" :disabled="busy || row.disabled" @click="chooseModel(row.ref)">
            <ProviderMark :provider="row.provider" :router="router" />
            <span class="choice-name">{{ row.name }}<small v-if="row.showRef">{{ row.ref }}</small></span>
            <span class="provider-label">{{ providers[row.provider] }}</span>
            <Icon v-if="selected === row.ref" name="check" :size="16" />
          </button>
          <p v-if="!choices.length" role="status">No matching models.</p>
        </div>
        </div>
        <p v-if="selectionNote" class="settings-help">{{ selectionNote }}</p>
        <template v-if="!picking && effortPath && !selectionNote">
          <div v-if="efforts && efforts.length > 1 && step >= 0" class="effort-track">
            <div class="effort-lane" aria-hidden="true">
              <div class="effort-fill" :style="{ width: `${100 * step / (efforts.length - 1)}%` }" />
            </div>
            <div class="stops" aria-hidden="true"><i v-for="value in efforts" :key="value" /></div>
            <input id="header-effort" ref="effortSlider" type="range" min="0" :max="efforts.length - 1" step="1" :value="step" :disabled="busy || uncertain"
              aria-label="Reasoning effort" :aria-valuetext="effortLabel(effort)" :title="`Reasoning effort: ${effortLabel(effort)}`"
              @input="setStep(Number(($event.target as HTMLInputElement).value))" @keydown.enter.prevent="changed && save()" />
          </div>
          <p v-if="efforts === null" class="settings-help">Supported effort choices are not known for this model.</p>
          <template v-else-if="step < 0">
            <p role="status">{{ effort ? `${effortLabel(effort)} is unavailable. ` : '' }}Choose a supported effort.</p>
            <div class="initial-effort" role="group" aria-label="Reasoning effort">
              <button v-for="(value, i) in efforts" :key="value" type="button" class="ghost" :disabled="busy" @click="setStep(i)">{{ effortLabel(value) }}</button>
            </div>
          </template>
        </template>
        <p v-else-if="!picking && !selectionNote">This model has no adjustable effort.</p>
      </template>
      <p v-else-if="!error" role="status">Model choices are unavailable.</p>
      <p v-if="error" role="alert" class="warn">{{ error }}</p>
      <div v-if="!picking && !loading && (changed || busy || error || !valid)" class="header-model-actions"><span>All chats</span><button type="button" class="ghost" @click="close()">Cancel</button><button type="button" class="primary" :disabled="busy || !valid || !changed || uncertain" @click="save">{{ busy ? 'Saving…' : 'Save' }}</button></div>
    </div>
  </div>
</template>

<style scoped>
.header-model-switcher { position: relative; min-width: 0; }
.header-model-switcher .chat-model { display: flex; align-items: center; gap: 7px; padding: 6px 11px; height: 34px; font-weight: 550; }
.chat-model .provider-mark { width: 16px; height: 16px; }
.chat-model .model-name, .choice-name, .choice-name small, .header-model-actions span { min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.chat-model .model-effort { color: var(--muted); font-weight: 450; }
.chat-model::after { margin-left: 2px; flex: none; transform: translateY(-2px) rotate(45deg); }
.chat-model[aria-expanded=true]::after { transform: translateY(2px) rotate(225deg); }
.header-model-popover {
  position: fixed; z-index: 9; width: min(330px, 100vw - 24px); overflow: auto; overscroll-behavior: contain;
  display: flex; flex-direction: column; gap: 10px; padding: 12px 14px 14px; border: 1px solid var(--rim);
  border-radius: calc(var(--radius-lg) + 6px); background: var(--panel); color: var(--fg); box-shadow: var(--shadow);
  text-align: left; font-size: 13px;
}
.header-model-popover > * { flex: none; }
.model-heading, .model-search, .header-model-actions, .initial-effort { display: flex; align-items: center; gap: 8px; }
.model-heading { width: 100%; padding: 7px; background: none; color: var(--fg); border: none; border-radius: var(--radius); font-size: 16px; font-weight: 560; }
.model-heading:hover { background: var(--over); }
.model-heading .provider-mark { margin-right: auto; }
.model-heading .icon { flex: none; margin-right: auto; color: var(--muted); }
.model-heading[aria-expanded=true] .icon { transform: rotate(90deg); }
.effort-name { color: var(--muted); font-weight: 450; white-space: nowrap; }
#model-browser { display: grid; gap: 10px; min-width: 0; }
.initial-effort { flex-wrap: wrap; }
p { margin: 0; }
.provider-label, .choice-name small, p:not(.warn), .header-model-actions span { color: var(--muted); font-size: 12px; font-weight: 400; }
.model-search { padding: 0 10px; background: var(--bg); color: var(--muted); border: 1px solid var(--line); border-radius: var(--radius); }
.model-search:focus-within { border-color: var(--accent); }
.model-search input { background: transparent; padding: 7px 0; color: var(--fg); border: none; outline: none; min-width: 0; flex: 1; }
#header-model { min-height: 88px; max-height: 230px; overflow-y: auto; padding: 3px; margin: -3px; overscroll-behavior: contain; }
.model-choice { display: grid; width: 100%; align-items: center; grid-template-columns: 28px minmax(0, 1fr) auto 16px; gap: 9px; color: var(--fg); padding: 7px 10px 7px 7px; background: none; border: 0; border-radius: var(--radius); text-align: left; font-weight: 520; }
.model-choice:hover:not(:disabled) { background: var(--over); color: var(--fg); }
.model-choice[aria-pressed=true], .model-choice[aria-pressed=true]:hover:not(:disabled) { background: var(--accent-soft); }
.model-choice > .icon { color: var(--accent); }
.choice-name small { display: block; font-size: 11px; }
.effort-track { --thumb: 31px; position: relative; height: 34px; isolation: isolate; }
.effort-track::before { content: ''; position: absolute; inset: 3px 0; background: color-mix(in srgb, var(--fg) 10%, var(--panel)); border-radius: 20px; box-shadow: inset 0 0 0 1px var(--line); }
/* Leave hit testing and keyboard behaviour to the native range. Its thumb can't
   animate between stops, so draw both the fill and thumb at one moving edge. */
.effort-lane { position: absolute; pointer-events: none; inset: 3px calc(var(--thumb) / 2); }
.effort-fill { position: relative; height: 100%; }
.effort-fill::before { content: ''; position: absolute; inset: 0 0 0 calc(var(--thumb) / -2); background: color-mix(in srgb, var(--accent) 45%, var(--panel)); border-radius: 20px 0 0 20px; }
.effort-fill::after { content: ''; position: absolute; top: 50%; left: 100%; translate: -50% -50%; width: var(--thumb); height: var(--thumb); border-radius: 50%; background: var(--fg); box-shadow: 0 1px 5px #0003; z-index: 1; }
.stops { position: absolute; pointer-events: none; inset: 0 calc((var(--thumb) - 5px) / 2); display: flex; justify-content: space-between; align-items: center; }
.stops i { width: 5px; height: 5px; border-radius: 50%; background: var(--fg); opacity: .44; }
#header-effort { position: relative; display: block; appearance: none; background: transparent; padding: 0; width: 100%; margin: 0; height: 34px; border: 0; border-radius: 20px; cursor: pointer; }
#header-effort::-webkit-slider-thumb { appearance: none; width: var(--thumb); height: var(--thumb); opacity: 0; }
#header-effort:focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; }
@media (prefers-reduced-motion: no-preference) {
  .effort-fill { transition: width 180ms cubic-bezier(.2,.8,.25,1); }
  .effort-fill::after { transition: scale 130ms ease; }
  .effort-track:active .effort-fill { transition-duration: 110ms; }
  .effort-track:active .effort-fill::after { scale: 1.06; }
}
@media (forced-colors: active) {
  .effort-fill::before { background: Highlight; }
  .effort-fill::after, .stops i { background: CanvasText; }
}
.header-model-actions { margin-top: 2px; }
.above .header-model-actions { order: -1; margin: 0; }
.header-model-actions span { margin-right: auto; }
.header-model-actions button { padding: 6px 14px; }
.header-model-actions .ghost { border: 0; }
@container (max-width: 330px) { .chat-model .provider-mark { display: none; } }
</style>
