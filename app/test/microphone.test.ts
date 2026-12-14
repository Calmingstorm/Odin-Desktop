// The app's one permission: the microphone, armed by the record button for one audio-only capture.
import { beforeEach, describe, expect, it } from 'vitest'
import { ARM_MS, armMicrophone, disarmMicrophone, microphoneRequest } from '../src/main/microphone'

const appUrl = (url: string): boolean => url.startsWith('app://odin/')
const audio = { mediaTypes: ['audio'], requestingUrl: 'app://odin/index.html', isMainFrame: true }
let now = 1_000
const clock = (): number => now

beforeEach(() => {
  disarmMicrophone()
  now = 1_000
})

describe('microphone permission', () => {
  it('denies everything until armed, then grants one audio-only capture from the app main frame', async () => {
    expect(microphoneRequest('media', audio, appUrl, clock)).toBe(false)
    expect(await armMicrophone({ platform: 'linux', now: clock })).toEqual({ ok: true, result: { granted: true } })
    expect(microphoneRequest('media', audio, appUrl, clock)).toBe(true)
    // Once per arming: the next request needs the record button again.
    expect(microphoneRequest('media', audio, appUrl, clock)).toBe(false)
  })

  it('never grants a camera, a mixed or empty request, another permission, a sub frame or another origin', async () => {
    const refused: Array<[string, Record<string, unknown> | undefined]> = [
      ['media', { ...audio, mediaTypes: ['video'] }],
      ['media', { ...audio, mediaTypes: ['audio', 'video'] }],
      ['media', { ...audio, mediaTypes: [] }],
      ['media', { ...audio, mediaTypes: undefined }],
      ['media', { ...audio, isMainFrame: false }],
      ['media', { ...audio, isMainFrame: undefined }],
      ['media', { ...audio, requestingUrl: 'https://example.com/' }],
      ['media', { ...audio, requestingUrl: undefined }],
      ['notifications', audio],
      ['media', undefined]
    ]
    for (const [permission, details] of refused) {
      await armMicrophone({ platform: 'linux', now: clock })
      expect(microphoneRequest(permission, details, appUrl, clock)).toBe(false)
    }
  })

  it('expires an arming after its window and when the window is hidden', async () => {
    await armMicrophone({ platform: 'win32', now: clock })
    now += ARM_MS + 1
    expect(microphoneRequest('media', audio, appUrl, clock)).toBe(false)
    await armMicrophone({ platform: 'win32', now: clock })
    disarmMicrophone()
    expect(microphoneRequest('media', audio, appUrl, clock)).toBe(false)
  })

  it("on macOS asks the system first, and arms nothing without the user's consent", async () => {
    let asked = 0
    const granted = { status: () => 'granted', ask: async () => { asked += 1; return true } }
    expect(await armMicrophone({ platform: 'darwin', now: clock, mediaAccess: granted })).toEqual({ ok: true, result: { granted: true } })
    expect(asked).toBe(0)
    expect(microphoneRequest('media', audio, appUrl, clock)).toBe(true)

    const refused = { status: () => 'denied', ask: async () => { asked += 1; return false } }
    expect(await armMicrophone({ platform: 'darwin', now: clock, mediaAccess: refused })).toEqual({ ok: true, result: { granted: false } })
    expect(asked).toBe(1)
    expect(microphoneRequest('media', audio, appUrl, clock)).toBe(false)

    const broken = { status: () => 'not-determined', ask: async (): Promise<boolean> => { throw new Error('no consent service') } }
    expect(await armMicrophone({ platform: 'darwin', now: clock, mediaAccess: broken })).toEqual({ ok: true, result: { granted: false } })

    const consents = { status: () => 'not-determined', ask: async () => true }
    expect(await armMicrophone({ platform: 'darwin', now: clock, mediaAccess: consents })).toEqual({ ok: true, result: { granted: true } })
  })

  it('a consent answer that arrives after a disarm or a newer arming arms nothing', async () => {
    const pending: Array<(granted: boolean) => void> = []
    const asking = { status: () => 'not-determined', ask: () => new Promise<boolean>((resolve) => pending.push(resolve)) }
    // Hidden while the system asks: the late yes is stale.
    const first = armMicrophone({ platform: 'darwin', now: clock, mediaAccess: asking })
    disarmMicrophone()
    pending[0]!(true)
    expect(await first).toEqual({ ok: true, result: { granted: false } })
    expect(microphoneRequest('media', audio, appUrl, clock)).toBe(false)
    // Two armings in flight: only the newer one's answer counts.
    const older = armMicrophone({ platform: 'darwin', now: clock, mediaAccess: asking })
    const newer = armMicrophone({ platform: 'darwin', now: clock, mediaAccess: asking })
    pending[2]!(true)
    expect(await newer).toEqual({ ok: true, result: { granted: true } })
    pending[1]!(true)
    expect(await older).toEqual({ ok: true, result: { granted: false } })
    expect(microphoneRequest('media', audio, appUrl, clock)).toBe(true)
    expect(microphoneRequest('media', audio, appUrl, clock)).toBe(false)
  })
})
