// The one permission the app ever grants: the microphone, for a voice note the user starts with the record button.
// The renderer arms it through IPC just before it asks for audio; the next audio-only capture request from the app's
// own main frame within ARM_MS is granted, once. Every other permission, camera and screen included, stays denied, and
// hiding the window, or its page going away, disarms it (security.ts keeps the rest of the guards). On macOS the
// system's own microphone consent comes first: without it nothing is armed, and an answer that arrives after a disarm
// (or a newer arming) arms nothing.
import type { Result } from '../shared/api'

export const ARM_MS = 15_000

export interface MicrophoneDeps {
  platform: NodeJS.Platform
  now: () => number
  /** macOS media consent (systemPreferences); absent elsewhere. */
  mediaAccess?: { status(): string; ask(): Promise<boolean> }
}

interface MediaRequestDetails {
  mediaTypes?: readonly string[]
  requestingUrl?: string
  isMainFrame?: boolean
}

let armedUntil = 0
// Each arming's own number; a disarm moves it on too, so a consent answer that comes back late arms nothing.
let generation = 0

export async function armMicrophone(deps: MicrophoneDeps): Promise<Result<{ granted: boolean }>> {
  const mine = ++generation
  armedUntil = 0
  if (deps.platform === 'darwin' && deps.mediaAccess) {
    let granted = deps.mediaAccess.status() === 'granted'
    if (!granted) {
      try {
        granted = await deps.mediaAccess.ask()
      } catch {
        granted = false
      }
    }
    if (!granted || mine !== generation) return { ok: true, result: { granted: false } }
  }
  armedUntil = deps.now() + ARM_MS
  return { ok: true, result: { granted: true } }
}

export function disarmMicrophone(): void {
  generation += 1
  armedUntil = 0
}

/** Electron's permission request: an armed, audio-only capture from the app's own main frame, once per arming. */
export function microphoneRequest(
  permission: string,
  details: MediaRequestDetails | undefined,
  isAppUrl: (url: string) => boolean,
  now: () => number = Date.now
): boolean {
  if (permission !== 'media' || armedUntil === 0 || now() > armedUntil) return false
  const types = details?.mediaTypes ?? []
  if (types.length !== 1 || types[0] !== 'audio') return false
  if (details?.isMainFrame !== true || !isAppUrl(details.requestingUrl ?? '')) return false
  armedUntil = 0
  return true
}
