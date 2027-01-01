import { ref } from 'vue'
import { viewPreference } from './view-preferences'

// Rendering only. The core's live_updates preference still controls generation.
export const revealUpdates = ref(true)
export const { save: setRevealUpdates, status: revealStatus } = viewPreference<boolean>('revealUpdates',
  raw => raw !== 'false', String, value => { revealUpdates.value = value })
export const defaultCaptions = ['Consulting the ravens…', 'Connecting the dots…', 'Untangling the runes…', 'Following a hunch…', 'Turning a few gears…', 'Pondering the finer points…'].join('\n')
export const workingCaptions = ref(defaultCaptions)
export const { save: saveCaptions, status: captionStatus } = viewPreference<string>('captions',
  raw => raw ?? defaultCaptions, String, value => { workingCaptions.value = value })
export function workingCaption(id: string): string {
  const lines = workingCaptions.value.split('\n').map(s => s.trim()).filter(Boolean)
  const seed = Array.from(id).reduce((n, c) => n + c.charCodeAt(0), 0)
  return lines.length ? lines[seed % lines.length]! : ''
}
