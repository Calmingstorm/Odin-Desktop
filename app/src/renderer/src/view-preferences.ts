import { ref } from 'vue'
import { odin } from './bridge'

const legacyKeys = {
  library: 'odin.chat-library.v1', themes: 'odin.themes.v1', enter: 'odin.composer.enter',
  revealUpdates: 'odin.activity.showUpdatesWhileRunning', captions: 'odin.activity.captions.v1'
}

// Read before mount. Edits are complete snapshots: show them immediately so the
// next edit builds on them, but roll back only to a confirmed snapshot.
export function viewPreference<T>(key: keyof typeof legacyKeys, decode: (raw: string | null) => T,
  encode: (value: T) => string, show: (value: T) => void) {
  const status = ref<'idle' | 'saving' | 'saved' | 'failed'>('idle')
  const profile = typeof window !== 'undefined' ? odin.viewPreferences?.[key] : undefined
  let legacy: string | null = null
  if (profile === undefined) {
    try { legacy = window.localStorage.getItem(legacyKeys[key]) } catch { /* No browser storage. */ }
  }
  let confirmed = decode(profile ?? legacy)
  show(confirmed)

  // Order migration and subsequent writes for this key, including rapid typing.
  let tail = Promise.resolve(true)
  function write(value: T, raw: string, migrating: boolean): Promise<boolean> {
    if (!migrating) { show(value); status.value = 'saving' }
    const operation: Promise<boolean> = tail.then(async () => {
      let ok = false
      try { ok = (await odin.setViewPreference(key, raw)).ok } catch { /* Bridge unavailable. */ }
      if (ok) {
        confirmed = value
        if (legacy !== null) {
          try { window.localStorage.removeItem(legacyKeys[key]) } catch { /* Profile takes precedence. */ }
          legacy = null
        }
      }
      if (tail === operation) {
        if (!ok) show(confirmed)
        status.value = ok ? (migrating ? 'idle' : 'saved') : 'failed'
      }
      return ok
    })
    tail = operation
    return operation
  }
  if (legacy !== null) void write(confirmed, legacy, true)
  return { save: (value: T) => write(value, encode(value), false), status }
}
