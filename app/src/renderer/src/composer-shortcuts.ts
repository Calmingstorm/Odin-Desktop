import { computed, ref } from 'vue'
import type { ComposerMode } from './store'

// A Desktop preference, not core configuration. Only the action name is stored.
const key = 'odin.composer.enter'
function readMode(): ComposerMode {
  try { return window.localStorage.getItem(key) === 'queue' ? 'queue' : 'steer' }
  catch { return 'steer' }
}

export const enterMode = ref<ComposerMode>(readMode())
export const modifiedMode = computed(() => enterMode.value === 'steer' ? 'queue' : 'steer')

export function saveEnterMode(value: string): boolean {
  if (value !== 'steer' && value !== 'queue') return false
  try { window.localStorage.setItem(key, value) }
  catch { return false }
  enterMode.value = value
  return true
}
