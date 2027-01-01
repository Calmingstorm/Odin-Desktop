<script setup lang="ts">
import { computed, nextTick, onBeforeUpdate, onUpdated, ref, watch } from 'vue'
import { ask } from '../dialog'
import { library, libraryError, moveChat, putFolder, removeFolder, tints, intervals, type Folder } from '../library'
import { isBusy, newConversation, select, state } from '../store'
import ConversationMenu from './ConversationMenu.vue'
import Icon from './Icon.vue'
import { unavailableText } from '../capability'
import { shortcutLabel } from '../shortcuts'

// The menu floats above the page, anchored to its ⋯ button, so the scrolling list can't clip it.
const menu = ref<{ id: string; top: number; left: number } | null>(null)
const nav = ref<HTMLElement | null>(null)
let opener: HTMLElement | null = null
let focusedBeforeUpdate: HTMLElement | null = null

function closeMenu(): void {
  // Restore before Rename/Reset/Delete capture their dialog opener, not a soon-removed menu item.
  if (opener?.isConnected) opener.focus()
  menu.value = null
}

onBeforeUpdate(() => {
  const active = document.activeElement as HTMLElement | null
  focusedBeforeUpdate = active && nav.value?.contains(active) ? active : null
})
onUpdated(() => {
  // Archive/delete can remove a focused row. Do not steal focus if the user has moved elsewhere.
  if (focusedBeforeUpdate && !focusedBeforeUpdate.isConnected && document.activeElement === document.body) {
    const target = nav.value?.querySelector<HTMLButtonElement>('.conv.active') ?? nav.value?.querySelector<HTMLButtonElement>('.conv, .new-conversation')
    target?.focus()
  }
})

function toggleMenu(event: MouseEvent | KeyboardEvent, id: string): void {
  if (menu.value?.id === id) {
    closeMenu()
    return
  }
  opener = event.currentTarget as HTMLElement
  const rect = opener.getBoundingClientRect()
  menu.value = { id, top: rect.bottom + 4, left: rect.right }
}
const emit = defineEmits<{ navigate: [] }>()
const trash = ref(false)
const editing = ref<string | null>(null)
const drag = ref('')
const drop = ref('')
const sorted = computed(() => [...state.conversations].sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at)))
const temporary = computed(() => sorted.value.filter(c => c.temporary))
const selected = computed(() => sorted.value.find(c => c.id === state.activeId))
watch(selected, (c, previous) => {
  if (!c || (c.id === previous?.id && c.temporary === previous.temporary)) return
  trash.value = !!c.temporary
  if (c.archived) state.showArchived = true
}, { immediate: true })
const archivedCount = computed(() => sorted.value.filter(c => !c.temporary && c.archived).length)
const sections = computed(() => {
  if (trash.value) return [{ id: 'trash', label: 'Trash', chats: temporary.value, folder: null }]
  const normal = sorted.value.filter(c => !c.archived && !c.temporary)
  const pinned = normal.filter(c => library.pins.includes(c.id))
  const others = normal.filter(c => !library.pins.includes(c.id))
  return [
    ...(pinned.length ? [{ id: 'pinned', label: 'Pinned', chats: pinned, folder: null }] : []),
    { id: 'folders', label: 'Folders', chats: [], folder: null },
    ...library.folders.map(folder => ({ id: folder.id, label: folder.name, folder, chats: others.filter(c => library.membership[c.id] === folder.id) })),
    { id: 'recent', label: 'Recent', folder: null, chats: others.filter(c => !library.membership[c.id]) },
    ...(state.showArchived ? [{ id: 'archived', label: 'Archived', folder: null, chats: sorted.value.filter(c => !c.temporary && c.archived) }] : [])
  ]
})
const retention = computed(() => library.retention ? `Deleted with files after ${intervals.get(library.retention)} of inactivity` : 'Automatic deletion is off')
function navigate(id: string): void {
  emit('navigate')
  void select(id)
}
async function create(temporary = false, folder?: string): Promise<void> {
  emit('navigate')
  trash.value = temporary
  await newConversation(temporary, folder ? id => moveChat(id, folder) : undefined, folder)
  await nextTick()
  if (state.view === 'chat' && !state.search.open) document.querySelector?.<HTMLElement>('textarea[aria-label="Message"]')?.focus()
}
async function nameFolder(folder?: Folder): Promise<void> {
  editing.value = null
  const name = await ask({ title: folder ? 'Rename folder' : 'New folder', message: '', confirmLabel: folder ? 'Rename' : 'Create', input: { value: folder?.name ?? '', label: 'Folder name', maxLength: 60 } })
  if (typeof name !== 'string' || !name.trim()) return
  putFolder(folder ? { ...folder, name } : { id: crypto.randomUUID(), name, tint: tints[library.folders.length % tints.length]!, expanded: true })
}
function finishDrag(folder?: string): void {
  if (drag.value && folder) moveChat(drag.value, folder === 'recent' ? undefined : folder)
  drag.value = drop.value = ''
}

function unreadLabel(count: number): string {
  return count > 99 ? '99+' : String(count)
}

/** When the conversation last changed: the time today, the weekday this week, else the date. */
function when(iso: string): string {
  const at = new Date(iso)
  if (Number.isNaN(at.getTime())) return ''
  const now = new Date()
  if (at.toDateString() === now.toDateString()) return at.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  const days = (now.getTime() - at.getTime()) / 86_400_000
  if (days >= 0 && days < 6) return at.toLocaleDateString([], { weekday: 'short' })
  return at.toLocaleDateString([], { month: 'short', day: 'numeric' })
}
</script>

<template>
  <nav ref="nav" class="library" aria-label="Conversations">
    <div class="split-action">
      <button class="side-action new-conversation" aria-label="New conversation" title="New conversation" @click="create()">
        <Icon name="compose" :size="18" :stroke="1.7" /> New chat
      </button>
      <button class="icon-btn temp-create" aria-label="New temporary chat" :title="`Temporary chat in Trash · ${retention}`" @click="create(true)"><Icon name="trash" :size="17" :stroke="1.65" /></button>
    </div>
    <button class="side-action conv-search" :title="`Search chats (${shortcutLabel('K')})`" :aria-expanded="state.search.open" :aria-controls="state.search.open ? 'conversation-search' : undefined" @click="emit('navigate'); state.search.open = !state.search.open">
      <Icon name="search" :size="18" :stroke="1.8" /> Search chats
      <kbd class="side-count" aria-hidden="true">{{ shortcutLabel('K') }}</kbd>
    </button>
    <p v-if="state.conversationsUnavailable" class="notice sidebar-notice" role="status">{{ unavailableText('Conversations') }}</p>
    <p v-if="libraryError" class="notice error" role="alert">{{ libraryError }}</p>
    <div class="library-scroll">
    <section v-for="s in sections" :key="s.id" :class="{ 'drop-target': drop === s.id }"
      @dragover.prevent="drop = drag && (s.folder || s.id === 'recent') ? s.id : ''" @drop.prevent="finishDrag(s.folder || s.id === 'recent' ? s.id : undefined)">
      <div v-if="s.folder" class="folder-row">
        <button class="side-action folder-toggle" :aria-expanded="s.folder.expanded" @click="putFolder({ ...s.folder, expanded: !s.folder.expanded })">
          <Icon name="folder" :class="s.folder.tint" :size="17" :stroke="1.7" /><span>{{ s.label }}</span><Icon class="direction" name="chevron" :size="13" />
        </button>
        <button class="icon-btn folder-actions" :aria-label="`Edit ${s.label} folder`" :aria-expanded="editing === s.id" @click="editing = editing === s.id ? null : s.id">⋯</button>
      </div>
      <h2 v-else class="group-label">{{ s.label }}
        <button v-if="s.id === 'folders'" class="icon-btn" aria-label="New folder" title="New folder" @click="nameFolder()"><Icon name="plus" :size="17" /></button>
      </h2>
      <div v-if="s.folder && editing === s.id" class="edit-folder">
        <button v-for="t in tints" :key="t" :class="t" :aria-label="`Color: ${t}`" :aria-pressed="s.folder.tint === t" @click="putFolder({ ...s.folder, tint: t })">●</button>
        <button @click="nameFolder(s.folder)">Rename</button>
        <button title="Keeps all chats" @click="removeFolder(s.id); editing = null">Ungroup</button>
      </div>
      <p v-if="trash" class="trash-info">{{ retention }}. Running tasks and drafts are protected.</p>
      <ul v-if="!s.folder || s.folder.expanded" :class="['conversations', { nested: s.folder }]">
      <li v-for="c in s.chats" :key="c.id" :class="['conv-row', { active: c.id === state.activeId }]" :draggable="!c.temporary && !c.archived" @dragstart="drag = c.id" @dragend="finishDrag()">
        <button :class="['conv', { active: c.id === state.activeId, archived: c.archived }]" :title="`${c.title} · ${when(c.updated_at)}`" :aria-current="c.id === state.activeId ? 'page' : undefined" :aria-label="`${c.title}${c.inherited_from ? `, thread from ${c.inherited_from.title}` : ''}${c.archived ? ', archived' : ''}${isBusy(c.id) ? ', Odin is working' : c.unread > 0 && c.id !== state.activeId ? `, ${c.unread} unread` : ''}`" @click="navigate(c.id)">
          <span class="conv-title"><span v-if="c.inherited_from" class="thread-mark" aria-hidden="true">↳ </span>{{ c.title }}</span>
          <span v-if="isBusy(c.id)" class="busy-dot" aria-hidden="true" />
          <span v-else-if="c.unread > 0 && c.id !== state.activeId" class="unread" aria-hidden="true">
            {{ unreadLabel(c.unread) }}
          </span>
        </button>
        <button class="conv-more" :aria-label="`Actions for ${c.title}`" aria-haspopup="menu" :aria-expanded="menu?.id === c.id" :aria-controls="menu?.id === c.id ? `conversation-menu-${c.id}` : undefined" @click.stop="toggleMenu($event, c.id)" @keydown.down.prevent="toggleMenu($event, c.id)">
          ⋯
        </button>
        <ConversationMenu v-if="menu?.id === c.id" :id="`conversation-menu-${c.id}`" :conversation="c" :top="menu.top" :left="menu.left" @close="closeMenu" />
      </li>
      <li v-if="s.folder"><button class="new-here" @click="create(false, s.id)"><Icon name="plus" :size="14" /> New chat here</button></li>
      </ul>
    </section>
    <button v-if="archivedCount && !trash" class="ghost show-archived" @click="state.showArchived = !state.showArchived">
      {{ state.showArchived ? 'Hide archived' : `Show archived (${archivedCount})` }}
    </button>
    </div>
    <button class="side-action trash-toggle" :aria-pressed="trash" @click="trash = !trash">
      <Icon :name="trash ? 'chats' : 'trash'" :size="18" :stroke="1.7" />{{ trash ? 'Back to chats' : 'Trash' }}<span v-if="!trash && temporary.length" class="side-count">{{ temporary.length }}</span>
    </button>
  </nav>
</template>
