import { computed, watch } from 'vue'
import { odin } from './bridge'
import { state } from './store'
import { loadSettings, settings } from './stores/settings'

/** Tools and Personality can change the shared revision while both switches are unmounted.
 * An event invalidates the old schema; never attach its revision to stale values or retry a write. */
export function useLiveUpdatesField() {
  const sameCore = computed(() => state.app.link === 'ready' && settings.metaEpoch === state.recoveryEpoch &&
    settings.metaCoreInstanceId === state.app.coreInstanceId)
  const current = computed(() => sameCore.value && (!state.settingsRevision ||
    state.settingsRevision === settings.meta?.revision || state.settingsRevision === settings.metaChange))
  const saving = computed(() => sameCore.value && settings.fields.live_updates?.status === 'saving')
  watch([() => state.app.link, () => state.app.coreInstanceId, () => state.recoveryEpoch, () => state.settingsRevision, saving], (_, previous) => {
    if (state.app.link !== 'ready' || current.value || saving.value || typeof odin.settingsSchema !== 'function') return
    // Settings owns the initial read, but not reconnection while General stays open.
    if (!previous.length && !settings.meta && state.view === 'settings') return
    void loadSettings().catch(() => undefined)
  }, { immediate: true })
  return computed(() => current.value || saving.value ? settings.meta?.fields.find((field) => field.path === 'live_updates') : undefined)
}
