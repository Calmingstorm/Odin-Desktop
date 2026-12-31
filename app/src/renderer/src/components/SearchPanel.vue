<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onBeforeUpdate, onMounted, onUpdated, ref, watch } from 'vue'
import type { SearchHit } from '../../../shared/api'
import { isTemporary, library } from '../library'
import { jumpTo, moreResults, openLatest, runSearch, state } from '../store'
import Icon from './Icon.vue'

const box = ref<HTMLInputElement | null>(null)
const query = ref(state.search.query)
const term = computed(() => query.value.trim())
const folderId = ref('')
const scope = computed(() => library.folders.find((folder) => folder.id === folderId.value))
const folders = computed(() => scope.value ? [] : library.folders.filter((folder) => folder.name.toLowerCase().includes(term.value.toLowerCase())))
const panel = ref<HTMLDialogElement | null>(null)
const results = ref<HTMLElement | null>(null)
const opener = document.activeElement as HTMLElement | null
let focusedBeforeUpdate: HTMLElement | null = null
let pagingTrigger: HTMLElement | null = null
let navigating = false
let timer: ReturnType<typeof setTimeout> | undefined
const pending = ref(false)
const searching = computed(() => Boolean(term.value && (pending.value || state.search.loading)))
const error = computed(() => term.value && !searching.value ? state.search.error : '')
const invalid = computed(() => Boolean(error.value && !state.search.unavailable))
const available = computed(() => state.conversations.filter((chat) => !isTemporary(chat.id)))
const folderCounts = computed(() => {
  const counts = new Map<string, number>()
  for (const chat of available.value) {
    const id = library.membership[chat.id]
    if (id && !chat.archived) counts.set(id, (counts.get(id) ?? 0) + 1)
  }
  return counts
})
const chats = computed(() => {
  const q = term.value.toLowerCase()
  const matches = available.value.filter((chat) => (!scope.value || library.membership[chat.id] === scope.value.id) &&
    (q ? chat.title.toLowerCase().includes(q) : !chat.archived))
  return matches.sort((a, b) => Number(b.title.toLowerCase().startsWith(q)) - Number(a.title.toLowerCase().startsWith(q)) ||
    Date.parse(b.updated_at) - Date.parse(a.updated_at)).slice(0, q || scope.value ? undefined : 4)
})
// Keep the previous page mounted during a replacement, but never resurrect hits from an earlier session.
const hasPage = ref(Boolean(term.value))
watch([term, searching], () => {
  if (!term.value) hasPage.value = false
  else if (!searching.value && state.search.query === term.value) hasPage.value = true
})
const hits = computed(() => hasPage.value ? state.search.hits.filter((hit) => !isTemporary(hit.conversation_id) &&
  (!scope.value || library.membership[hit.conversation_id] === scope.value.id)) : [])
const hasMore = computed(() => Boolean(hasPage.value && state.search.nextCursor))
const empty = computed(() => !chats.value.length && !folders.value.length && !hits.value.length && !searching.value && !error.value && !hasMore.value)
const statusText = computed(() => {
  if (!term.value) {
    if (scope.value) return chats.value.length ? 'Chats in this folder' : 'This folder is empty.'
    return chats.value.length ? 'Suggested chats' : 'Search by title or a word from a message.'
  }
  if (searching.value) return 'Searching…'
  if (error.value) return ''
  const count = hits.value.length
  if (!count && !hasMore.value) return empty.value ? 'No matches.' : 'No matching messages.'
  return `${count} message result${count === 1 ? '' : 's'}${hasMore.value ? ', more available' : ''}.`
})

watch(term, (value) => {
  clearTimeout(timer)
  pending.value = Boolean(value)
  if (value) timer = setTimeout(submit, 200)
  if (results.value) results.value.scrollTop = 0
}, { flush: 'sync' })

onBeforeUnmount(() => {
  clearTimeout(timer)
  // Start the next session with suggestions even if an old search finishes late.
  state.search.query = ''
  const restore = document.activeElement && panel.value?.contains(document.activeElement)
  panel.value?.close?.()
  if (restore && opener?.isConnected) opener.focus()
  if (restore && document.activeElement === document.body && !navigating) document.querySelector?.<HTMLElement>('[aria-label="Message"]')?.focus()
})
onBeforeUpdate(() => {
  const active = document.activeElement as HTMLElement | null
  focusedBeforeUpdate = active && panel.value?.contains(active) ? active : null
})
onUpdated(() => {
  // Results remain mounted while loading. If a settled search removes the focused hit/page control,
  // keep the user in Search, rather than silently dropping focus onto the document body.
  if (focusedBeforeUpdate && focusedBeforeUpdate !== pagingTrigger && !focusedBeforeUpdate.isConnected && document.activeElement === document.body) box.value?.focus()
})

onMounted(() => {
  panel.value?.showModal?.()
  box.value?.focus()
  box.value?.select?.()
})

function close(): void { state.search.open = false }

function browse(id = ''): void {
  folderId.value = id
  query.value = ''
  if (results.value) results.value.scrollTop = 0
  box.value?.focus()
}

function chatMeta(id: string): string {
  if (scope.value) return ''
  return library.folders.find((folder) => folder.id === library.membership[id])?.name ?? (library.pins.includes(id) ? 'Pinned' : '')
}

function backdrop(event: MouseEvent): void {
  const rect = panel.value!.getBoundingClientRect()
  if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) close()
}

function titleOf(id: string): string {
  return state.conversations.find((c) => c.id === id)?.title ?? 'Deleted conversation'
}

function when(iso: string): string {
  return iso ? new Date(iso).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : ''
}

function highlight(text: string): string[] {
  const start = term.value ? text.toLowerCase().indexOf(term.value.toLowerCase()) : -1
  return start < 0 ? [text] : [text.slice(0, start), text.slice(start, start + term.value.length), text.slice(start + term.value.length)]
}

function submit(): void {
  clearTimeout(timer)
  pending.value = false
  if (term.value && !(state.search.loading && state.search.query === term.value)) void runSearch(term.value)
}

// Move real focus so each result is announced as a button. Tab remains native in the modal.
function onKey(event: KeyboardEvent): void {
  if (event.isComposing || event.altKey || event.ctrlKey || event.metaKey) return
  if (event.key === 'Escape') {
    event.preventDefault()
    event.stopPropagation()
    close()
    return
  }
  const fromBox = event.target === box.value
  if (fromBox && event.key === 'Backspace' && !query.value && scope.value) { browse(); return }
  const enter = fromBox && event.key === 'Enter'
  if (!enter && event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
  event.preventDefault()
  const options = Array.from(results.value!.querySelectorAll<HTMLButtonElement>('button:not([aria-disabled="true"])'))
  if (enter) {
    if (options[0]) { options[0].focus(); options[0].click() }
    else if (pending.value || error.value) submit()
    return
  }
  const index = options.findIndex((option) => option === event.target)
  const next = index < 0 ? (event.key === 'ArrowDown' ? 0 : options.length - 1) : index + (event.key === 'ArrowDown' ? 1 : -1)
  const target = options[next] ?? box.value
  target?.focus()
}

async function openChat(id: string): Promise<void> {
  if (isTemporary(id)) return
  close()
  void openLatest(id)
  await nextTick()
  if (state.activeId === id) document.querySelector?.<HTMLElement>('[aria-label="Message"]')?.focus()
}

async function openHit(event: MouseEvent, hit: SearchHit): Promise<void> {
  if (searching.value || isTemporary(hit.conversation_id)) return
  const trigger = event.currentTarget as HTMLElement
  navigating = true
  close()
  await jumpTo(hit)
  await nextTick()
  // Dismissing a native dialog restores its opener. Don't steal focus if the user moved on during the jump.
  if ((document.activeElement === trigger || document.activeElement === opener || document.activeElement === document.body) &&
      !state.search.open && state.highlightId === hit.message_id && state.activeId === hit.conversation_id) {
    document.getElementById(`m-${hit.message_id}`)?.focus()
  }
}

async function more(event: MouseEvent): Promise<void> {
  if (searching.value) return
  const trigger = event.currentTarget as HTMLElement
  pagingTrigger = trigger
  const previous = new Set(hits.value.map((hit) => hit.message_id))
  await moreResults()
  await nextTick()
  // The final page removes More results; focus the first new hit instead of losing the keyboard position.
  if (!trigger.isConnected && focusedBeforeUpdate === trigger && document.activeElement === document.body) {
    const added = hits.value.find((hit) => !previous.has(hit.message_id))
    const target = added ? document.getElementById(`search-hit-${added.message_id}`) : box.value
    target?.focus()
  }
  pagingTrigger = null
}
</script>

<template>
  <dialog id="conversation-search" ref="panel" class="search-panel" aria-label="Conversation search" aria-modal="true"
    @keydown="onKey" @cancel.prevent="close" @click.self="backdrop">
    <form class="search-form" role="search" @submit.prevent="submit">
      <Icon name="search" :size="21" />
      <input
        ref="box"
        v-model="query"
        autofocus
        autocomplete="off"
        type="search"
        :placeholder="scope ? 'Search in folder' : 'Search chats'"
        :aria-label="scope ? `Search in ${scope.name}` : 'Search all conversations'"
        aria-controls="conversation-search-results"
        :aria-invalid="invalid || undefined"
        :aria-describedby="error ? 'conversation-search-error' : 'search-keys'"
      />
      <button type="button" class="ghost" aria-label="Close search" @click="close">
        <svg width="18" height="18" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="m6 6 12 12M6 18 18 6" /></svg>
      </button>
    </form>
    <button v-if="scope" class="finder-scope" :aria-label="`${scope.name}: search all chats`" title="Search all chats" @click="browse()">
      <Icon name="folder" :class="scope.tint" :size="16" /><span>{{ scope.name }}</span><span aria-hidden="true">×</span>
    </button>
    <div id="conversation-search-results" ref="results" class="finder-results">
      <p class="search-note" role="status" aria-atomic="true">{{ statusText }}</p>
      <p v-if="error" id="conversation-search-error" :class="['search-note', { warn: !state.search.unavailable }]" :role="state.search.unavailable ? 'status' : 'alert'">{{ error }}</p>
      <template v-if="chats.length">
        <h2 v-if="term">Matching chats</h2>
        <ul :aria-label="term ? 'Matching chats' : scope ? 'Chats in this folder' : 'Suggested chats'">
          <li v-for="chat in chats" :key="chat.id">
            <button class="finder-row" @click="openChat(chat.id)">
              <Icon name="chats" :size="18" />
              <span class="finder-copy">
                <b><template v-for="(part, i) of highlight(chat.title)" :key="i"><mark v-if="i === 1">{{ part }}</mark><template v-else>{{ part }}</template></template></b>
                <small>{{ state.views?.[chat.id]?.messages.at(-1)?.text.slice(0, 135) || when(chat.updated_at) }}</small>
              </span>
              <span class="hit-meta">{{ chat.archived ? 'Archived' : chatMeta(chat.id) }}</span>
              <span class="finder-go" aria-hidden="true">↵</span>
            </button>
          </li>
        </ul>
      </template>
      <template v-if="folders.length">
        <h2>Folders</h2>
        <ul aria-label="Folders">
          <li v-for="folder in folders" :key="folder.id">
            <button class="finder-row" @click="browse(folder.id)">
              <Icon name="folder" :class="folder.tint" :size="18" />
              <span class="finder-copy"><b>{{ folder.name }}</b></span>
              <span class="hit-meta">{{ folderCounts.get(folder.id) ?? 0 }} {{ folderCounts.get(folder.id) === 1 ? 'chat' : 'chats' }}</span>
              <Icon class="finder-go" name="chevron" :size="16" />
            </button>
          </li>
        </ul>
      </template>
      <h2 v-if="hits.length">Matching messages</h2>
      <ul class="search-hits" aria-label="Search results" :aria-busy="searching">
        <li v-for="hit in hits" :key="hit.message_id">
          <button :id="`search-hit-${hit.message_id}`" class="hit finder-row" :aria-disabled="searching || undefined" @click="openHit($event, hit)">
            <Icon name="chats" :size="18" />
            <span class="finder-copy">
              <b>{{ titleOf(hit.conversation_id) }}</b>
              <small class="hit-snippet"><template v-for="(part, i) of highlight(hit.snippet)" :key="i"><mark v-if="i === 1">{{ part }}</mark><template v-else>{{ part }}</template></template></small>
            </span>
            <span class="hit-meta">{{ when(hit.created_at) }}</span>
            <span class="finder-go" aria-hidden="true">↵</span>
          </button>
        </li>
      </ul>
      <button v-if="hasMore" class="ghost more" :aria-disabled="searching || undefined" @click="more">More results</button>
      <div v-if="term && empty" class="finder-empty">
        <Icon name="search" :size="26" />
        <strong>No matching chats</strong>
        Try a different title or a word from a message.
      </div>
    </div>
    <footer id="search-keys">
      <span><kbd>↑</kbd><kbd>↓</kbd> Navigate</span>
      <span><kbd>Enter</kbd> Open</span>
      <span><kbd>Esc</kbd> Close</span>
    </footer>
  </dialog>
</template>

<style scoped>
dialog.search-panel {
  position: fixed; inset: 0; margin: auto; padding: 0; width: 590px; max-width: calc(100vw - 28px);
  height: min(525px, 81dvh); max-height: calc(100dvh - 32px); overflow: hidden;
  background: var(--panel); color: var(--fg); border: 1px solid var(--rim); border-radius: 21px;
  box-shadow: 0 22px 80px #0003;
}
dialog[open] { display: flex; flex-direction: column; }
dialog::backdrop { background: #06070b68; backdrop-filter: blur(4px); }
.search-form { display: flex; flex: none; align-items: center; gap: 12px; color: var(--muted); margin: 0; padding: 13px 15px 13px 21px; border-bottom: 1px solid var(--line); }
.search-form input { flex: 1; min-width: 0; color: var(--fg); padding: 6px 0; background: none; border: 0; font-size: 16px; }
.search-form input::placeholder { color: var(--muted); }
.search-form input:focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; border-radius: 4px; }
.search-form .ghost { display: grid; place-items: center; border: 0; padding: 8px; border-radius: 50%; }
.finder-scope { display: flex; align-items: center; gap: 7px; padding: 5px 10px; align-self: flex-start; max-width: calc(100% - 36px); margin: 12px 18px 0; background: var(--over); border: none; border-radius: 15px; font-size: 13px; }
.finder-scope span:first-of-type { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.Sage { color: var(--ok); }
.Iris { color: var(--accent); }
.Rose { color: var(--bad); }
.Amber { color: var(--warn); }
.Sky { color: light-dark(#37699c, #94bce7); }
.finder-results { overflow-y: auto; overscroll-behavior: contain; flex: 1; padding: 0 10px 10px; }
.finder-results ul { list-style: none; margin: 0; padding: 0; }
.finder-results h2, .search-note { margin: 12px 11px 5px; color: var(--muted); font-size: 13px; font-weight: 500; overflow-wrap: anywhere; }
.search-note.warn { color: var(--warn); }
.finder-row {
  display: flex; flex-direction: row; align-items: center; gap: 13px; width: 100%; padding: 10px 13px;
  border: none; border-radius: 11px; background: transparent; text-align: left; color: var(--muted); line-height: 1.4;
}
.finder-row[aria-disabled=true], .more[aria-disabled=true] { opacity: .6; cursor: default; }
.finder-row:hover, .finder-row:focus-visible,
dialog:has(input:focus):not(:has(.finder-row:hover)) ul:first-of-type li:first-child .finder-row:not([aria-disabled=true]) { background: var(--over); }
.finder-copy { flex: 1; min-width: 0; }
.finder-copy b, .finder-copy small, .hit-meta { display: block; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.finder-copy b { font-size: 14px; font-weight: 500; color: var(--fg); }
.finder-copy small { font-size: 12.5px; margin-top: 3px; }
.finder-row mark { background: none; color: var(--accent); font-weight: 600; }
.hit-meta { font-size: 12px; max-width: 25%; }
.hit-meta:empty { display: none; }
.finder-go { font-size: 17px; visibility: hidden; }
.finder-row:is(:hover, :focus-visible) .finder-go { visibility: visible; }
.finder-empty { padding: 54px 12px; color: var(--muted); text-align: center; font-size: 13px; }
.finder-empty strong { display: block; margin: 10px 0 4px; font-size: 15px; color: var(--fg); }
footer { display: flex; flex-wrap: wrap; gap: 16px; border-top: 1px solid var(--line); padding: 12px 21px; font-size: 12px; color: var(--muted); }
footer kbd { border: 1px solid var(--rim); border-radius: 5px; padding: 1px 5px; margin-right: 3px; color: var(--fg); }
footer span:last-child { margin-left: auto; }
@media (max-width: 600px) {
  .finder-row { gap: 9px; padding: 10px 8px; }
  .hit-meta { display: none; }
  footer { gap: 8px; padding: 10px 13px; font-size: 11px; }
}
@media (max-height: 410px) { footer { display: none; } }
</style>
