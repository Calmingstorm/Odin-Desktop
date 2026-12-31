<script setup lang="ts">
import { computed, onUnmounted, toRef, nextTick, ref, watch, type Component } from 'vue'
import { odin } from '../bridge'
import CodexAccounts from '../components/CodexAccounts.vue'
import Icon from '../components/Icon.vue'
import { NAV, navOf } from '../settings-form'
import { presentationFor, presentationDestination, restartFields } from '../settings-presentation'
import { settingsControlId } from '../settings-accessibility'
import Advanced from './settings/Advanced.vue'
import DataPrivacy from './settings/DataPrivacy.vue'
import { state } from '../store'
import { loadSettings, onSettingsMount, settings } from '../stores/settings'
import General from './settings/General.vue'
import Themes from './settings/Themes.vue'
import Hosts from './settings/Hosts.vue'
import Mcp from './settings/Mcp.vue'
import Personality from './settings/Personality.vue'
import Skills from './settings/Skills.vue'
import Tools from './settings/Tools.vue'
import Work from './settings/Work.vue'

/** Panels for what isn't a plain setting: the app's own settings, accounts, tools, skills and MCP servers. */
const PANELS: Record<string, Component> = {
  general: General,
  themes: Themes,
  models: CodexAccounts,
  tools: Tools,
  skills: Skills,
  mcp: Mcp,
  hosts: Hosts,
  work: Work,
  personality: Personality,
  data: DataPrivacy,
  advanced: Advanced
}

const active = toRef(state, 'settingsSection')
const fields = computed(() => settings.meta?.fields ?? [])
const pages = [...NAV, { id: 'advanced', title: 'Advanced settings' }]
const pageTitle = (id: string) => pages.find((page) => page.id === id)?.title ?? 'General'
const title = computed(() => pageTitle(active.value))
const groups: Record<string, string> = { general: 'Preferences', tools: 'Capabilities', hosts: 'Workspace' }
const icons: Record<string, string> = {
  themes: 'M12 3a9 9 0 1 0 0 18h1a2 2 0 0 0 1.5-3.4 2.4 2.4 0 0 1 1.8-4H18a3 3 0 0 0 3-3C21 6.4 17 3 12 3ZM7 11h.1M10 7.5h.1M15 7.5h.1',
  general: 'M4 7h9m4 0h3M4 17h3m4 0h9M17 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0M11 17a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
  models: 'm12 3 10 5-10 5L2 8Zm-10 9 10 5 10-5M2 16l10 5 10-5',
  personality: 'M16 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM4 21a8 8 0 0 1 16 0',
  tools: 'M20 5l-5 5-3-3 5-5a6 6 0 0 0-7 8L3 17a2.8 2.8 0 0 0 4 4l7-7a6 6 0 0 0 6-9Z',
  skills: 'm9 4 2.5 6.5L18 13l-6.5 2.5L9 22l-2.5-6.5L1 13l5.5-2.5ZM19 2v6m-3-3h6',
  mcp: 'M8 3v5m8-5v5M5 8h14v3a7 7 0 0 1-14 0Zm7 10v4',
  hosts: 'M3 4h18v13H3Zm5 17h8m-4-4v4M7 8l2.5 2.5L7 13m6 0h3',
  work: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 7v5l4 2',
  data: 'm12 2 8 3v6q0 7-8 11-8-4-8-11V5Zm-4 9 3 3 5-5',
  advanced: 'm8 6-6 6 6 6m8-12 6 6-6 6M14 4l-4 16'
}
const descriptions: Record<string, string> = {
  themes: 'Pick a palette for each mode, or design your own. Themes stay on this device.',
  general: 'Your profile, appearance, conversations and notifications.',
  models: 'Choose models, manage providers and check account quotas.',
  personality: 'Choose how Odin speaks and save your own presets.',
  tools: 'Manage built-in tools, browser access, email and computer use.',
  skills: 'Create, test and manage custom skills.',
  mcp: 'Connect external tools through Model Context Protocol servers.',
  hosts: 'Manage computers, SSH keys, trust and command access.',
  work: 'Manage schedules, webhooks, integrations and running work.',
  data: 'Manage memory, conversations, usage, logs and audit records.',
  advanced: 'Review execution limits, compatibility and retention policies.'
}

interface Destination {
  page: string
  label: string
  keywords?: string
  control?: string
  path?: string
  subsection?: string
}
// Dedicated workflows and desktop preferences don't come from the core schema.
const shortcuts: Destination[] = [
  { page: 'general', label: 'Your name', keywords: 'profile display', control: 'display-name' },
  { page: 'general', label: 'Your picture', keywords: 'profile avatar photo' },
  { page: 'general', label: 'Show updates while working', keywords: 'live progress notes tool activity collapse', control: 'activity-preview' },
  { page: 'general', label: 'Working captions', keywords: 'spinner indicator working text lines phrases ravens', control: 'working-captions' },
  { page: 'general', label: 'Theme', keywords: 'appearance light dark system' },
  { page: 'themes', label: 'Theme designer', keywords: 'appearance custom colors colours accent chat layout typography font size corners palette syntax presets light dark', control: 'design-theme' },
  { page: 'general', label: 'Delete temporary chats after', keywords: 'conversations trash retention cleanup files', control: 'chat-retention' },
  { page: 'general', label: 'Enter while Odin is working', keywords: 'keyboard shortcut steer queue send', control: 'composer-enter-mode' },
  { page: 'general', label: 'Start Odin when you log in', keywords: 'startup autostart tray', control: 'start-at-login' },
  { page: 'general', label: 'Desktop notifications', control: 'notifications-enabled' },
  { page: 'general', label: 'Show message previews in notifications', control: 'notification-previews' },
  { page: 'general', label: 'Quiet hours', keywords: 'mute notifications', control: 'quiet-hours-enabled' },
  { page: 'general', label: 'About', keywords: 'version release build licence runtime' },
  { page: 'general', label: 'Support and advanced', keywords: 'settings folder diagnostics' },
  { page: 'general', label: 'Import from Odin', keywords: 'migration', control: 'settings-target-importer' },
  { page: 'models', label: 'Accounts and quota', keywords: 'codex usage sign in' },
  { page: 'models', label: 'Providers', keywords: 'ollama codex compatible', control: 'settings-target-providers' },
  { page: 'personality', label: 'Your presets', keywords: 'custom identity voice' },
  { page: 'tools', label: 'Built-in tools', keywords: 'enabled disabled' },
  { page: 'tools', label: 'Timeouts', keywords: 'deadlines' },
  { page: 'mcp', label: 'Tool limits', keywords: 'maximum tools per server' },
  { page: 'hosts', label: "Odin's key", keywords: 'ssh public key' },
  { page: 'hosts', label: 'Trust and command access', keywords: 'governor' },
  { page: 'work', label: 'Schedules', keywords: 'cron automation tasks' },
  { page: 'work', label: 'Incoming webhooks', keywords: 'events' },
  { page: 'work', label: 'Outgoing webhooks', keywords: 'events integrations' },
  { page: 'work', label: 'Running now', keywords: 'tasks' },
  { page: 'data', label: 'Memory and knowledge', keywords: 'named lists learned entries context', subsection: 'Memory and knowledge' },
  { page: 'data', label: 'Conversations', keywords: 'archive restore delete chats', subsection: 'Conversations' },
  { page: 'data', label: 'Usage, logs and audit', keywords: 'health preserved work computer use report', subsection: 'Usage, logs and audit' }
]
const query = ref('')
const searchBox = ref<HTMLInputElement | null>(null)
const scroller = ref<HTMLElement | null>(null)
const searching = computed(() => Boolean(query.value.trim()))
const destinations = computed(() => {
  const entries: Destination[] = pages.map(({ id, title }) => ({ page: id, label: title, keywords: descriptions[id] }))
  entries.push(...shortcuts)
  const seen = new Set(entries.map((item) => `${item.page}:${item.label}`))
  // Only public presentation copy is searchable. Never index values, secrets or raw schema keys.
  for (const field of fields.value) {
    const entry = presentationFor(field.path)
    const page = presentationDestination(field.path)
    if (!entry || !page || seen.has(`${page}:${entry.label}`)) continue
    seen.add(`${page}:${entry.label}`)
    entries.push({ page, label: entry.label, keywords: `${entry.category} ${entry.help}`, path: field.path })
  }
  return entries
})
const matches = computed(() => {
  const words = query.value.toLowerCase().trim().split(/\s+/)
  const titleMatch = (item: Destination) => words.every((word) => item.label.toLowerCase().includes(word))
  return destinations.value.filter((item) => {
    const haystack = `${item.label} ${pageTitle(item.page)} ${item.keywords ?? ''}`.toLowerCase()
    return words.every((word) => haystack.includes(word))
  }).sort((a, b) => Number(titleMatch(b)) - Number(titleMatch(a)))
})

function navigate(page: string): void {
  query.value = ''
  state.settingsTarget = ''
  active.value = page
  if (scroller.value) scroller.value.scrollTop = 0
}
watch([active, query], () => { if (scroller.value) scroller.value.scrollTop = 0 })

function escape(event: KeyboardEvent): void {
  const target = event.target as HTMLElement
  if (event.defaultPrevented || event.isComposing || target.closest?.('dialog, [role="dialog"], [role="menu"]')) return
  if (query.value) {
    event.preventDefault()
    query.value = ''
    searchBox.value?.focus()
  } else if (target === searchBox.value || !target.closest?.('input, textarea, select, [contenteditable]')) {
    state.view = 'chat'
  }
}

function searchKey(event: KeyboardEvent): void {
  if (event.isComposing || !searching.value) return
  if (event.key === 'Enter' && matches.value[0]) void choose(matches.value[0])
  else moveResult(event)
}

function moveResult(event: KeyboardEvent): void {
  if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
  event.preventDefault()
  const rows = Array.from(scroller.value?.querySelectorAll<HTMLButtonElement>('.settings-match') ?? [])
  const index = rows.findIndex((row) => row === event.target)
  const next = event.key === 'ArrowDown' ? index + 1 : index < 0 ? rows.length - 1 : index - 1
  const target = rows[next] ?? searchBox.value
  target?.focus()
}

async function choose(item: Destination): Promise<void> {
  if (item.path) return reveal(item.path)
  navigate(item.page)
  await nextTick()
  const subsection = item.subsection && selectSubsection(item.subsection)
  focusTarget((item.control && document.getElementById(item.control)) || subsection || findLabel(item.label))
}

function selectSubsection(name: string): HTMLButtonElement | undefined {
  const button = Array.from(scroller.value?.querySelectorAll?.<HTMLButtonElement>('.settings-subnav button') ?? [])
    .find((node) => node.textContent === name)
  button?.click()
  return button
}

function findLabel(label: string): HTMLElement | undefined {
  return Array.from(scroller.value?.querySelectorAll?.<HTMLElement>('.settings-row-label, .settings-section-header h3') ?? [])
    .find((node) => node.textContent === label)
}

// Some management panels use their own control ids instead of a settings editor.
const managedIds: Record<string, string> = {
  'personality.preset': 'personality-preset', 'personality.custom_name': 'personality-name',
  'personality.custom_identity': 'personality-identity', 'personality.custom_voice': 'personality-voice',
  'tools.default_host': 'hosts-default', 'tools.allow_host_tofu': 'hosts-tofu',
  'tools.command_timeout_seconds': 'tool-timeout-default', 'mcp.enabled': 'mcp-enabled',
  'mcp.max_published_tools_per_server': 'mcp-limit-server', 'mcp.max_published_tools_global': 'mcp-limit-global'
}
const needsRestart = computed(() => restartFields(fields.value).length > 0)
const pending = computed(() => {
  const seen = new Set<string>()
  return restartFields(fields.value).filter((field) => {
    const presentation = presentationFor(field.path)
    if (!presentation || !presentationDestination(field.path) || seen.has(presentation.path)) return false
    seen.add(presentation.path)
    return true
  })
})
const exitNote = ref('')
const revealed = ref('')
async function exit(): Promise<void> {
  try { const result = await odin.exitOdin(); exitNote.value = result.ok ? 'Odin is closing…' : result.error.message }
  catch { exitNote.value = 'Exit could not be requested. Use Exit Odin in the application menu.' }
}
async function reveal(path: string): Promise<void> {
  revealed.value = `${path}:${Date.now()}`
  const page = presentationDestination(path) ?? navOf(path)
  navigate(PANELS[page] ? page : 'general')
  await nextTick()
  if (path === 'learning.enabled' || path === 'search.enabled') {
    selectSubsection('Memory and knowledge')
    await nextTick()
  }
  const presentation = presentationFor(path)
  const key = presentation?.path ?? path
  const id = managedIds[key] ?? settingsControlId(presentation ? 'curated' : 'field', key)
  focusTarget(document.getElementById(id) ?? (presentation && findLabel(presentation.label)))
}

function focusTarget(element?: HTMLElement | null): void {
  const target = (element?.matches?.(':disabled') ? element.closest<HTMLElement>('.settings-row') : element)
    ?? document.getElementById('settings-section-title')
  for (let parent = target?.parentElement; parent; parent = parent.parentElement) {
    if (parent.tagName === 'DETAILS') (parent as HTMLDetailsElement).open = true
  }
  if (target && !target.hasAttribute?.('tabindex') && target.tabIndex < 0) target.tabIndex = -1
  target?.scrollIntoView?.({ block: 'center' })
  target?.focus()
}

// A destination set by openSettings(section, target): once it has rendered, scroll there and move focus to it, once.
// Settings may still be loading, so each change retries; a failed load gives up and leaves focus on Back.
watch(() => [state.settingsTarget, active.value, settings.meta, settings.error, settings.unavailable] as const, async () => {
  if (!state.settingsTarget) return
  query.value = ''
  await nextTick()
  const target = state.settingsTarget
  const element = target ? document.getElementById(`settings-target-${target}`) : null
  if (!element && !settings.error && !settings.unavailable) return
  state.settingsTarget = ''
  if (!element) { document.querySelector<HTMLElement>('.settings-nav .back')?.focus(); return }
  element.scrollIntoView?.({ block: 'start' })
  element.focus()
}, { immediate: true })
onUnmounted(() => { state.settingsTarget = '' })

onSettingsMount(loadSettings)
</script>

<template>
  <main class="settings" aria-label="Settings" @keydown.esc="escape">
    <nav class="settings-nav" aria-label="Settings sections">
      <button class="ghost back" @click="state.view = 'chat'">← Back to chat</button>
      <h1>Settings</h1>
      <label class="preferences-search">
        <Icon name="search" :size="16" />
        <input ref="searchBox" v-model="query" type="search" aria-label="Search settings" placeholder="Search settings" autocomplete="off" @keydown="searchKey" />
      </label>
      <div class="preferences-list">
        <template v-for="section in NAV" :key="section.id">
          <div v-if="groups[section.id]" class="preferences-group">{{ groups[section.id] }}</div>
          <button
            :data-testid="`settings-section-${section.id}`"
            :class="['settings-nav-item', { active: !searching && section.id === active }]"
            :aria-current="!searching && section.id === active ? 'page' : undefined"
            @click="navigate(section.id)"
          >
            <svg viewBox="0 0 24 24" class="page-icon" aria-hidden="true"><path :d="icons[section.id]" /></svg>{{ section.title }}
          </button>
        </template>
      </div>
    </nav>
    <section ref="scroller" class="settings-body" tabindex="0" :aria-label="searching ? 'Settings search results' : `${title} settings content`">
      <div v-if="searching" class="settings-content">
        <h2>Search settings</h2>
        <p class="preferences-description" role="status" aria-atomic="true">{{ matches.length ? `${matches.length} ${matches.length === 1 ? 'result' : 'results'} for “${query.trim()}”` : 'No matches. Try “model”, “Trash” or “notifications”.' }}</p>
        <button v-for="item in matches" :key="`${item.page}:${item.label}`" class="settings-match" @click="choose(item)" @keydown="moveResult">
          <svg viewBox="0 0 24 24" class="page-icon" aria-hidden="true"><path :d="icons[item.page]" /></svg>
          <span>{{ item.label }}<small>{{ item.label === pageTitle(item.page) ? descriptions[item.page] : pageTitle(item.page) }}</small></span>
          <Icon name="chevron" :size="16" />
        </button>
        <button v-if="!matches.length" class="ghost" @click="query = ''; searchBox?.focus()">Clear search</button>
      </div>
      <!-- Keep the underlying page mounted so searching and clearing doesn't discard edits or repeat reads. -->
      <div v-show="!searching" class="settings-content">
        <button v-if="active === 'advanced'" class="ghost advanced-back" @click="navigate('general')">← General</button>
        <h2 id="settings-section-title" tabindex="-1">{{ title }}</h2>
        <p class="preferences-description">{{ descriptions[active] }}</p>
        <aside v-if="needsRestart" class="settings-restart" aria-label="Changes requiring restart">
          <p>Some changes need Odin to restart. Exit Odin, then open it again.</p>
          <div class="settings-actions"><button v-for="field in pending" :key="field.path" class="ghost" @click="reveal(field.path)">{{ presentationFor(field.path)?.label }}</button></div>
          <button class="ghost" @click="exit">Exit Odin</button>
          <p v-if="exitNote" role="status">{{ exitNote }}</p>
          <p class="settings-help">Closing the window keeps Odin running.</p>
        </aside>
        <p v-if="settings.error" class="warn" role="status">
          {{ settings.error }} <button class="ghost" @click="loadSettings(true)">Try again</button>
        </p>
        <p v-if="settings.unavailable" class="capability-unavailable" role="status">Settings are unavailable.</p>
        <aside v-if="settings.notice" class="settings-restart"><p role="status">{{ settings.notice }}</p><button class="ghost" @click="loadSettings(true)">Refresh saved settings</button></aside>
        <Advanced v-if="active === 'advanced'" :reveal="revealed" />
        <component :is="PANELS[active]" v-else-if="PANELS[active]" v-bind="active === 'models' || active === 'tools' ? { reveal: revealed } : {}" />
      </div>
    </section>
    <button class="settings-close" aria-label="Close settings" title="Close settings (Esc)" @click="state.view = 'chat'">
      <svg viewBox="0 0 24 24" class="page-icon" aria-hidden="true"><path d="m6 6 12 12M6 18 18 6" /></svg>
    </button>
  </main>
</template>

<style scoped>
main.settings {
  position: relative; display: grid; grid-template-columns: 252px minmax(0, 1fr);
  grid-template-rows: minmax(0, 1fr); min-width: 0; min-height: 0; height: 100%; width: 100%;
  overflow: hidden; background: var(--bg); color: var(--fg);
}
.settings .settings-nav {
  display: flex; flex-direction: column; min-width: 0; overflow-y: auto; padding: 0 12px; gap: 0;
  background: var(--side); border: 0; border-right: 1px solid var(--line); max-height: none;
}
.settings-nav .back, .settings-nav .settings-nav-item, .settings-close, .settings-match {
  display: flex; align-items: center; gap: 11px; padding: 8px 12px; border-radius: 10px;
  color: var(--fg); background: transparent; border: 0; text-align: left; font-weight: 400;
}
.settings-nav .back { margin: 13px 0 17px; color: var(--muted); font-size: 13px; }
.settings-nav h1 { margin: 0 12px 17px; font-size: 23px; letter-spacing: -.7px; font-weight: 600; }
.preferences-search {
  display: flex; flex: none; align-items: center; gap: 8px; color: var(--muted); background: var(--over);
  border: 1px solid var(--line); border-radius: 10px; min-height: 37px; margin: 0 4px 10px; padding: 0 11px;
}
.preferences-search:focus-within { border-color: var(--accent); }
.preferences-search input { font: inherit; font-size: 13px; min-width: 0; flex: 1; background: none; border: none; padding: 7px 0; color: var(--fg); }
.preferences-search input:focus-visible { outline: 2px solid var(--accent); outline-offset: 0; border-radius: 6px; }
.preferences-search input::placeholder { color: var(--muted); }
.preferences-list { padding-bottom: 14px; }
.preferences-group { font-size: 11.5px; font-weight: 500; color: var(--muted); margin: 14px 0 6px 12px; }
.settings-nav .settings-nav-item { margin: 1px 0; width: 100%; font-size: 13.5px; min-height: 37px; box-shadow: none; }
.page-icon { width: 17px; height: 17px; flex: none; color: var(--muted); stroke: currentColor; fill: none; stroke-width: 1.8; stroke-linejoin: round; stroke-linecap: round; }
.settings-nav button:hover, .settings-close:hover, .settings-match:hover { background: var(--over); color: var(--fg); }
.settings-nav .settings-nav-item.active { background: color-mix(in srgb, var(--fg) 10%, transparent); font-weight: 500; }
.settings-nav-item.active .page-icon { color: var(--accent); }
.settings .settings-body { min-width: 0; overflow: auto; overscroll-behavior: contain; scrollbar-gutter: stable; padding: 0 52px; }
.settings-body:focus-visible { outline-offset: -3px; }
.settings-body .settings-content { max-width: 720px; margin: clamp(42px, 8vh, 95px) auto 88px; --settings-padding: 21px; }
.settings-content > h2, .settings-content > #settings-section-title { margin: 0 0 5px; font-size: 27px; font-weight: 550; letter-spacing: -.8px; overflow-wrap: anywhere; }
.preferences-description { color: var(--muted); font-size: 14px; margin: 0 0 27px; overflow-wrap: anywhere; }
.advanced-back { margin-bottom: 18px; }
.settings-close { position: absolute; top: 17px; right: 24px; padding: 8px; border: 1px solid var(--line); border-radius: 50%; background: var(--bg); }
.settings-match { width: 100%; font-size: 14px; padding: 16px 8px; border-bottom: 1px solid var(--line); border-radius: 0; gap: 14px; }
.settings-match span { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.settings-match small { display: block; font-size: 12px; color: var(--muted); margin-top: 4px; }
.settings-content :deep(.settings-section) { margin: 30px 0 0; }
.settings-content :deep(.settings-section-header) { margin-bottom: 10px; }
.settings-content :deep(.settings-section-header h3) { color: var(--muted); font-size: 13px; font-weight: 550; }
.settings-content :deep(.settings-card) { border-radius: 16px; background: color-mix(in srgb, var(--raise) 56%, var(--bg)); }
.settings-content :deep(.settings-row) { align-items: center; column-gap: 22px; padding-block: 18px; font-size: 14px; }
.settings-content :deep(.settings-row-copy .settings-row-label) { font-size: 14.5px; font-weight: 500; overflow-wrap: anywhere; }
.settings-content :deep(.settings-row-description) { font-size: 12.5px; margin-top: 3px; line-height: 1.55; }
.settings-content :deep(.settings-row-control :is(input:not([type=checkbox]), select, textarea)) { border-color: var(--rim); font-size: 13px; }
.settings-content :deep(.settings-row-control > .settings-switch:only-child) { margin-left: auto; }
.settings-content :deep(:is(input:not([type=checkbox],[type=radio],[type=range],[type=color]), textarea, select):focus) {
  border-color: var(--accent); outline: 2px solid color-mix(in srgb, var(--accent) 32%, transparent); outline-offset: 1px;
}
.settings-content :deep(:is(input, textarea, select):focus-visible) { outline-color: var(--accent); }
.settings-content :deep(.settings-segmented[aria-label="Theme"]) { flex: 1; gap: 10px; border: none; padding: 0; justify-content: flex-end; }
.settings-content :deep(.settings-segmented[aria-label="Theme"] button) {
  background: none; padding: 0; font-size: 12px; color: var(--muted); flex: 1 1 50px; max-width: 76px;
}
.settings-content :deep(.settings-segmented[aria-label="Theme"] button::before) {
  content: ''; display: block; height: 46px; border: 1px solid var(--rim); border-radius: 8px; margin-bottom: 7px;
  background: linear-gradient(115deg, #dadad8 23%, #fbfbf9 23% 50%, #27282c 50%);
}
.settings-content :deep(.settings-segmented[aria-label="Theme"] button:nth-child(2)::before) { background: linear-gradient(to right, #16171a 27%, #25262a 27%); }
.settings-content :deep(.settings-segmented[aria-label="Theme"] button:nth-child(3)::before) { background: linear-gradient(to right, #e0e0df 27%, #fdfdfa 27%); }
.settings-content :deep(.settings-segmented[aria-label="Theme"] button[aria-pressed=true]) { color: var(--fg); font-weight: 550; }
.settings-content :deep(.settings-segmented[aria-label="Theme"] button[aria-pressed=true]::before) { outline: 2px solid var(--accent); outline-offset: 2px; }
@media (max-width: 980px) {
  main.settings { grid-template-columns: 222px minmax(0, 1fr); }
  .settings .settings-body { padding-inline: 29px; }
  .settings-body .settings-content { margin-top: 62px; --settings-padding: 16px; }
  .settings-close { top: 12px; right: 18px; }
}
@media (max-width: 760px) {
  main.settings { grid-template-columns: minmax(0, 1fr); grid-template-rows: auto minmax(0, 1fr); }
  .settings .settings-nav { border: 0; border-bottom: 1px solid var(--line); max-height: 50vh; }
  .settings-nav h1 { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  .settings-nav .back { width: fit-content; margin: 6px 0 4px; padding-left: 4px; }
  .preferences-search { margin: 2px 3px 6px; }
  .preferences-list { display: flex; gap: 4px; flex: none; overflow-x: auto; padding: 3px 4px 6px; }
  .preferences-group, .preferences-list .page-icon { display: none; }
  .settings-nav .settings-nav-item { flex: none; width: auto; min-height: 31px; font-size: 12.5px; padding: 0 11px; }
  .settings-close { top: 7px; right: 13px; border: 0; padding: 6px; background: var(--side); }
  .settings .settings-body { padding-inline: 17px; }
  .settings-body .settings-content { margin: 24px auto 60px; }
  .settings-content > h2, .settings-content > #settings-section-title { font-size: 23px; }
  .preferences-description { font-size: 13px; margin-bottom: 19px; }
  .settings-content :deep(.settings-section) { margin-top: 23px; }
  .settings-content :deep(.settings-row) { padding-block: 15px; column-gap: 12px; }
}
</style>
