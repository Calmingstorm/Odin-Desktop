import { ref } from 'vue'

// Rendering only. The core's live_updates preference still controls generation.
const key = 'odin.activity.showUpdatesWhileRunning'
function initial(): boolean {
  try { return window.localStorage.getItem(key) !== 'false' } catch { return true }
}
export const revealUpdates = ref(initial())
const captionsKey = 'odin.activity.captions.v1'
export const defaultCaptions = ['Consulting the ravens…', 'Connecting the dots…', 'Untangling the runes…', 'Following a hunch…', 'Turning a few gears…', 'Pondering the finer points…'].join('\n')
function readCaptions(): string {
  try { return window.localStorage.getItem(captionsKey) ?? defaultCaptions } catch { return defaultCaptions }
}
export const workingCaptions = ref(readCaptions())
export function saveCaptions(text: string): boolean {
  try { window.localStorage.setItem(captionsKey, text) } catch { return false }
  workingCaptions.value = text
  return true
}
export function workingCaption(id: string): string {
  const lines = workingCaptions.value.split('\n').map(s => s.trim()).filter(Boolean)
  const seed = Array.from(id).reduce((n, c) => n + c.charCodeAt(0), 0)
  return lines.length ? lines[seed % lines.length]! : ''
}
export function setRevealUpdates(value: boolean): boolean {
  try { window.localStorage.setItem(key, String(value)) } catch { return false }
  revealUpdates.value = value
  return true
}
