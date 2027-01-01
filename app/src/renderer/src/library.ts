import { reactive, ref } from 'vue'

export const tints = ['Sage', 'Iris', 'Amber', 'Rose', 'Sky'] as const
type Tint = typeof tints[number]
export interface Folder { id: string; name: string; tint: Tint; expanded: boolean }
interface Library { folders: Folder[]; pins: string[]; membership: Record<string, string> }
const key = 'odin.chat-library.v1'
export const libraryError = ref('')

function readLibrary(): Library {
  const defaults: Library = { folders: [], pins: [], membership: {} }
  try {
    const raw = window.localStorage.getItem(key)
    if (!raw) return defaults
    const data: Library = JSON.parse(raw)
    const folders = data.folders.filter(f => typeof f.id === 'string' && typeof f.name === 'string' && tints.includes(f.tint))
    const pins = data.pins.filter(id => typeof id === 'string')
    const membership = Object.fromEntries(Object.entries(data.membership).filter(([, id]) => folders.some(f => f.id === id)))
    return { folders, pins, membership }
  } catch {
    return defaults
  }
}
export const library = reactive(readLibrary())
function save(next: Library): boolean {
  try { window.localStorage.setItem(key, JSON.stringify(next)) }
  catch { libraryError.value = 'Could not save your chat preferences on this device.'; return false }
  libraryError.value = ''
  Object.assign(library, next)
  return true
}
export function putFolder(folder: Folder): boolean {
  if (!folder.name.trim()) return false
  const next = library.folders.slice()
  const i = next.findIndex(f => f.id === folder.id)
  next[i < 0 ? next.length : i] = { ...folder, name: folder.name.trim().slice(0, 60) }
  return save({ ...library, folders: next })
}
export function removeFolder(folder: string): void {
  save({ ...library, folders: library.folders.filter(f => f.id !== folder),
    membership: Object.fromEntries(Object.entries(library.membership).filter(([, id]) => folder !== id)) })
}
export function moveChat(id: string, folder?: string): void {
  if (folder && !library.folders.some(f => f.id === folder)) return
  const membership = { ...library.membership }
  if (folder) membership[id] = folder
  else delete membership[id]
  save({ ...library, membership, pins: library.pins.filter(pin => pin !== id),
    folders: library.folders.map(f => f.id === folder ? { ...f, expanded: true } : f) })
}
export function togglePin(id: string): void {
  save({ ...library, pins: library.pins.includes(id) ? library.pins.filter(pin => pin !== id) : [id, ...library.pins] })
}
