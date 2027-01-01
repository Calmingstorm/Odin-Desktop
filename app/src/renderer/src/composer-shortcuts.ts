import { computed, ref } from 'vue'
import type { ComposerMode } from './store'
import { viewPreference } from './view-preferences'

// A Desktop preference, not core configuration. Only the action name is stored.
export const enterMode = ref<ComposerMode>('steer')
const { save, status: enterStatus } = viewPreference<ComposerMode>('enter',
  raw => raw === 'queue' ? 'queue' : 'steer', String, value => { enterMode.value = value })
export { enterStatus }
export const modifiedMode = computed(() => enterMode.value === 'steer' ? 'queue' : 'steer')

export async function saveEnterMode(value: string): Promise<boolean> {
  if (value !== 'steer' && value !== 'queue') return false
  return save(value)
}
