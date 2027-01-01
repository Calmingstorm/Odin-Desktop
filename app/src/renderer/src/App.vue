<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { init, keepConversation, markReadIfAttentive, openSettings, state } from './store'
import FirstRunBanner from './components/FirstRunBanner.vue'
import ConfirmDialog from './components/ConfirmDialog.vue'
import CleanupNotice from './components/CleanupNotice.vue'
import ChatStatus from './components/ChatStatus.vue'
import ConversationList from './components/ConversationList.vue'
import Sidebar from './components/Sidebar.vue'
import Icon from './components/Icon.vue'
import AwayList from './components/AwayList.vue'
import { collectTemporary } from './temporary'
import { intervals, library } from './library'
import MessageList from './components/MessageList.vue'
import Composer from './components/Composer.vue'
import SearchPanel from './components/SearchPanel.vue'
import WorkPanel from './components/WorkPanel.vue'
import SettingsView from './views/Settings.vue'
import { work } from './stores/work'
import { dialog } from './dialog'
import { commandKey } from './shortcuts'

let settingsOpener: HTMLElement | null = null
watch(() => state.view, async (view) => {
  const focusAtTransition = document.activeElement
  if (view === 'settings') {
    settingsOpener = document.activeElement instanceof HTMLElement ? document.activeElement : null
    // A targeted opening (openSettings with a destination) owns its focus; Settings moves it there.
    const targeted = Boolean(state.settingsTarget)
    await nextTick()
    if (state.view !== view || dialog.current || targeted) return
    document.querySelector<HTMLElement>('.settings-nav .back')?.focus()
  } else {
    await nextTick()
    if (state.view !== view) return
    // Explicit work navigation owns its history focus, and a rail button keeps the focus it has; generic Back/Ctrl+,
    // restoration must not pre-empt either.
    if (focusAtTransition instanceof HTMLElement && focusAtTransition.closest('.work-link, .sidebar')) return
    if (dialog.current) return
    if (settingsOpener?.isConnected && !collapsed.value) settingsOpener.focus()
    else document.querySelector<HTMLElement>('[aria-label="Message"]')?.focus()
    settingsOpener = null
  }
})

const small = window.matchMedia?.('(max-width: 760px)')
const compact = ref(small?.matches ?? false)
const collapsed = ref(compact.value)
const overlay = computed(() => compact.value && !collapsed.value && state.view === 'chat')
function resize(): void {
  compact.value = small?.matches ?? false
  collapsed.value = compact.value
}
function toggleSidebar(): void {
  collapsed.value = !collapsed.value
  void nextTick(() => document.querySelector<HTMLElement>(collapsed.value ? '.open-sidebar' : '.close-sidebar')?.focus())
}
function dismissMobile(): void { if (compact.value) collapsed.value = true }
watch(() => state.activeId, dismissMobile)
watch(() => state.view, dismissMobile)
watch(() => state.view === 'chat' && !state.search.open, (shown) => {
  if (shown && state.activeId && active.value?.unread) void markReadIfAttentive(state.activeId)
}, { flush: 'post' })
function onKey(event: KeyboardEvent): void {
  // Background view shortcuts are not part of a modal's keyboard context.
  if (dialog.current) return
  if (state.view === 'chat' && commandKey(event) && ((event.shiftKey && event.key.toLowerCase() === 'f') || event.key.toLowerCase() === 'k')) {
    event.preventDefault()
    dismissMobile()
    state.search.open = !state.search.open
  } else if (event.key === 'Escape' && overlay.value && !state.search.open && !event.defaultPrevented) {
    toggleSidebar()
  } else if (commandKey(event) && event.key === ',') {
    event.preventDefault()
    if (state.search.open) state.search.open = false
    if (state.view === 'settings') state.view = 'chat'
    else openSettings()
  }
}

let sweepTimer: ReturnType<typeof setInterval>
onMounted(() => {
  window.addEventListener('keydown', onKey)
  small?.addEventListener?.('change', resize)
  sweepTimer = setInterval(() => { void collectTemporary().catch(() => undefined) }, 60_000)
  void init()
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKey)
  small?.removeEventListener?.('change', resize)
  clearInterval(sweepTimer)
})

const active = computed(() => state.conversations.find((c) => c.id === state.activeId) ?? null)
const temporary = computed(() => active.value?.temporary || state.homeDraft?.temporary)
const home = computed(() => {
  if (state.homeDraft && !state.activeId) return true
  const c = active.value
  const v = c && state.views[c.id]
  return !!v?.hasData && !c?.inherited_from && !v.messages.length && !v.running && !v.queued.length && !v.unresolved.length &&
    !v.recent.length && !state.jump && !state.pending.some(p => p.conversation_id === state.activeId)
})
const workOpen = computed(() => state.view === 'chat' && work.open)
</script>

<template>
  <div class="shell" :class="{ 'work-open': workOpen, 'work-wide': workOpen && work.wide, 'settings-open': state.view === 'settings', collapsed }">
    <CleanupNotice />
    <div v-if="overlay" class="side-shade" @click="toggleSidebar" />
    <Sidebar v-show="state.view === 'chat' && !collapsed" @collapse="toggleSidebar" @navigate="dismissMobile">
      <ConversationList @navigate="dismissMobile" />
    </Sidebar>
    <main v-if="state.view === 'chat'" class="main" :class="{ home }" :inert="overlay">
      <header class="topbar">
        <button v-if="collapsed" class="icon-btn open-sidebar" aria-label="Open sidebar" title="Open sidebar" @click="toggleSidebar"><Icon name="sidebar" :size="18" /></button>
        <button v-if="collapsed" class="icon-btn" aria-label="Search chats" title="Search chats" @click="state.search.open = true"><Icon name="search" :size="18" /></button>
        <h1 :class="{ 'sr-only': home && !temporary }">{{ temporary ? 'Temporary chat' : home ? 'New chat' : active?.title ?? 'Odin' }}</h1>
        <button v-if="active?.temporary" class="ghost keep-chat" @click="keepConversation(active.id)">Keep chat</button>
        <ChatStatus />
      </header>
      <FirstRunBanner dismissible />
      <SearchPanel v-if="state.search.open" />
      <MessageList />
      <div class="composer">
        <Composer />
        <p v-if="temporary" class="temporary-note">{{ active ? 'In Trash' : 'Goes to Trash on send' }} · {{ library.retention ? `Deleted with its files after ${intervals.get(library.retention)} of inactivity` : 'Automatic deletion is off' }}</p>
      </div>
      <AwayList v-if="home && !temporary" />
    </main>
    <SettingsView v-else class="main" />
    <WorkPanel v-if="workOpen" class="work-column" :inert="overlay" />
    <ConfirmDialog />
  </div>
</template>
