// The record button's recorder, driven through a fake bridge, microphone and MediaRecorder.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { AttachmentRef, Result } from '../../src/shared/api'

type Recorder = typeof import('../../src/renderer/src/stores/recorder')
type Composer = typeof import('../../src/renderer/src/stores/composer')

class FakeTrack {
  stopped = false
  onended: (() => void) | null = null
  stop(): void { this.stopped = true }
}

class FakeStream {
  readonly tracks = [new FakeTrack()]
  getTracks(): FakeTrack[] { return this.tracks }
  getAudioTracks(): FakeTrack[] { return this.tracks }
}

let recorders: FakeMediaRecorder[] = []
let silentStop = false
let refuseRecorder = false
let refuseStart = false
// The encoder reports nothing when asked to stop: its last data and stop event come later, if ever.
let lateStop = false

class FakeMediaRecorder {
  static isTypeSupported(type: string): boolean { return type === 'audio/webm;codecs=opus' }
  ondataavailable: ((event: { data: Blob }) => void) | null = null
  onstop: (() => void) | null = null
  onerror: ((event: unknown) => void) | null = null
  state: 'inactive' | 'recording' = 'inactive'
  started = 0
  constructor(readonly stream: FakeStream, readonly options: { mimeType: string }) {
    if (refuseRecorder) throw new Error('no recorder')
    recorders.push(this)
  }
  start(slice: number): void {
    if (refuseStart) throw new DOMException('failed to start', 'NotSupportedError')
    this.started = slice
    this.state = 'recording'
  }
  stop(): void {
    if (lateStop) return
    this.state = 'inactive'
    this.ondataavailable?.({ data: new Blob([new Uint8Array([1, 2, 3])], { type: 'audio/webm' }) })
    this.ondataavailable?.({ data: new Blob([]) })
    if (!silentStop) this.onstop?.()
  }
}

const bytes = (...values: number[]): { data: Blob } => ({ data: new Blob([new Uint8Array(values)], { type: 'audio/webm' }) })

let granted = true
let armFails = false
let armRejects = false
let mediaError: { name: string } | null = null
let heldMedia: Array<() => void> = []
let holdMedia = false
let streams: FakeStream[] = []
let stopListeners: Array<() => void> = []
let uploads: Array<{ id: string; resolve: (r: Result<AttachmentRef>) => void }> = []
let staged: Array<{ name: string; mime: string; size: number }> = []
let perTurn = 10
let holdStaging: Promise<void> | null = null

function bridge() {
  return {
    armMicrophone: async () => {
      if (armRejects) throw new Error('the bridge itself failed')
      return armFails
        ? { ok: false, error: { code: 'internal', message: 'The core is gone.' } }
        : { ok: true, result: { granted } }
    },
    onRecordingStop: (listener: () => void) => (stopListeners.push(listener), () => undefined),
    attachBytes: async (p: { name: string; mime: string; data: Uint8Array }) => {
      if (holdStaging) await holdStaging
      staged.push({ name: p.name, mime: p.mime, size: p.data.length })
      return { ok: true, result: { id: `id-${staged.length}`, name: p.name, mime: p.mime, size: p.data.length } }
    },
    uploadAttachment: (p: { id: string }) => new Promise<Result<AttachmentRef>>((resolve) => uploads.push({ id: p.id, resolve })),
    cancelAttachment: async () => ({ ok: true, result: { cancelled: true } }),
    onAttachmentProgress: () => () => undefined,
    status: async () => ({ ok: true, result: { limits: { attachments_per_turn: perTurn } } })
  }
}

let recorder: Recorder
let composer: Composer

async function until(check: () => boolean): Promise<void> {
  for (let i = 0; i < 300; i++) {
    if (check()) return
    await new Promise((r) => setTimeout(r, 2))
  }
  throw new Error('timed out waiting for condition')
}

beforeEach(async () => {
  vi.resetModules()
  recorders = []
  silentStop = false
  refuseRecorder = false
  refuseStart = false
  lateStop = false
  perTurn = 10
  holdStaging = null
  granted = true
  armFails = false
  armRejects = false
  mediaError = null
  heldMedia = []
  holdMedia = false
  streams = []
  stopListeners = []
  uploads = []
  staged = []
  vi.stubGlobal('window', { odin: bridge() })
  vi.stubGlobal('MediaRecorder', FakeMediaRecorder)
  vi.stubGlobal('navigator', {
    mediaDevices: {
      getUserMedia: async (constraints: unknown) => {
        expect(constraints).toMatchObject({ audio: { channelCount: 1 }, video: false })
        if (holdMedia) await new Promise<void>((resolve) => heldMedia.push(resolve))
        if (mediaError) throw mediaError
        const stream = new FakeStream()
        streams.push(stream)
        return stream
      }
    }
  })
  recorder = await import('../../src/renderer/src/stores/recorder')
  composer = await import('../../src/renderer/src/stores/composer')
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('the record button', () => {
  it('records a voice note into its conversation, releases the microphone and sends it as a voice note', async () => {
    await recorder.startRecording('c1')
    expect(recorder.recorder.phase).toBe('recording')
    expect(recorders[0]!.options.mimeType).toBe('audio/webm;codecs=opus')
    expect(recorders[0]!.started).toBe(1000)
    await recorder.stopRecording(true)
    expect(streams[0]!.tracks[0]!.stopped).toBe(true)
    expect(recorder.recorder.phase).toBe('idle')
    expect(staged).toEqual([{ name: expect.stringMatching(/^Voice note \d{4}-\d\d-\d\d \d\d\.\d\d\.\d\d\.webm$/), mime: 'audio/webm', size: 3 }])
    const note = composer.attachmentsFor('c1')[0]!
    expect(note).toMatchObject({ voiceNote: true, seconds: 1, status: 'uploading' })
    expect(note.previewUrl).toMatch(/^blob:/)
    uploads[0]!.resolve({ ok: true, result: { ref: 'ref-1', name: note.name, mime: 'audio/webm', size: 3 } })
    await until(() => composer.attachmentsFor('c1')[0]?.status === 'ready')
    expect(composer.readyAttachments('c1')).toEqual([{ ref: 'ref-1', add_to_knowledge: false, voice_note: true }])
  })

  it('discards a take, and refuses a second start while one is running', async () => {
    await recorder.startRecording('c1')
    await recorder.startRecording('c1')
    expect(recorders).toHaveLength(1)
    await recorder.stopRecording(false)
    expect(streams[0]!.tracks[0]!.stopped).toBe(true)
    expect(staged).toEqual([])
    expect(composer.attachmentsFor('c1')).toEqual([])
    // Stopping again, with nothing recording, does nothing.
    await recorder.stopRecording(true)
    expect(staged).toEqual([])
  })

  it('keeps the take when the window is hidden or the microphone goes away', async () => {
    await recorder.startRecording('c1')
    stopListeners.forEach((listener) => listener())
    await until(() => staged.length === 1)
    await recorder.startRecording('c2')
    streams[1]!.tracks[0]!.onended?.()
    await until(() => staged.length === 2)
    expect(composer.attachmentsFor('c2')[0]?.voiceNote).toBe(true)
  })

  it('says why when the microphone is refused, missing, busy or the system has it off', async () => {
    granted = false
    await recorder.startRecording('c1')
    expect(recorder.recorder).toMatchObject({ phase: 'idle', error: expect.stringMatching(/access is off/) })
    granted = true
    armFails = true
    await recorder.startRecording('c1')
    expect(recorder.recorder.error).toBe('The core is gone.')
    armFails = false
    const cases: Array<[string, RegExp]> = [
      ['NotAllowedError', /access was refused/], ['SecurityError', /access was refused/], ['NotFoundError', /No microphone/],
      ['OverconstrainedError', /No microphone/], ['NotReadableError', /in use/], ['AbortError', /couldn't start recording/]
    ]
    for (const [name, message] of cases) {
      mediaError = { name }
      await recorder.startRecording('c1')
      expect(recorder.recorder).toMatchObject({ phase: 'idle', error: expect.stringMatching(message) })
    }
    mediaError = null
    refuseRecorder = true
    await recorder.startRecording('c1')
    expect(recorder.recorder.error).toBe("Recording isn't available here.")
    expect(streams.at(-1)!.tracks[0]!.stopped).toBe(true)
  })

  it('releases a microphone granted after the start was cancelled', async () => {
    holdMedia = true
    const starting = recorder.startRecording('c1')
    await until(() => heldMedia.length === 1)
    expect(recorder.recorder.phase).toBe('starting')
    await recorder.stopRecording(true)
    expect(recorder.recorder.phase).toBe('idle')
    heldMedia[0]!()
    await starting
    expect(streams[0]!.tracks[0]!.stopped).toBe(true)
    expect(recorders).toHaveLength(0)
    // A cancelled start that then fails says nothing.
    mediaError = { name: 'NotAllowedError' }
    const failing = recorder.startRecording('c1')
    await until(() => heldMedia.length === 2)
    await recorder.stopRecording(true)
    heldMedia[1]!()
    await failing
    expect(recorder.recorder.error).toBe('')
  })

  it('stops on its own before the longest part Odin listens to, and does not wait on a silent recorder', async () => {
    vi.useFakeTimers()
    let now = 0
    vi.spyOn(performance, 'now').mockImplementation(() => now)
    await recorder.startRecording('c1')
    now = 61_000
    await vi.advanceTimersByTimeAsync(250)
    expect(recorder.recorder.elapsed).toBe(61)
    silentStop = true
    now = recorder.MAX_SECONDS * 1000
    await vi.advanceTimersByTimeAsync(250)
    await vi.advanceTimersByTimeAsync(2_000)
    vi.useRealTimers()
    await until(() => staged.length === 1)
    expect(composer.attachmentsFor('c1')[0]!.seconds).toBe(recorder.MAX_SECONDS)
  })

  for (const keep of [false, true]) {
    it(`a take whose ${keep ? 'Done' : 'Discard'} timed out gives nothing to the next conversation's take`, async () => {
      vi.useFakeTimers()
      await recorder.startRecording('c1')
      recorders[0]!.ondataavailable?.(bytes(9))
      lateStop = true
      const stopping = recorder.stopRecording(keep)
      await vi.advanceTimersByTimeAsync(2_000)
      await stopping
      vi.useRealTimers()
      expect(streams[0]!.tracks[0]!.stopped).toBe(true)
      expect(staged.map((s) => s.size)).toEqual(keep ? [1] : [])
      lateStop = false
      await recorder.startRecording('c2')
      // The first take's encoder and track report late: its final data, its stop and its track ending.
      recorders[0]!.ondataavailable?.(bytes(7, 7, 7, 7))
      recorders[0]!.onstop?.()
      streams[0]!.tracks[0]!.onended?.()
      expect(recorder.recorder).toMatchObject({ phase: 'recording', conversationId: 'c2' })
      await recorder.stopRecording(true)
      expect(staged.map((s) => s.size)).toEqual(keep ? [1, 3] : [3])
      expect(composer.attachmentsFor('c2')).toHaveLength(1)
    })
  }

  it('a recorder that cannot start or that fails while recording releases the microphone and keeps nothing', async () => {
    refuseStart = true
    await recorder.startRecording('c1')
    expect(recorder.recorder).toMatchObject({ phase: 'idle', error: "Odin couldn't start recording." })
    expect(streams[0]!.tracks[0]!.stopped).toBe(true)
    // Stopping afterwards (hiding the window, say) has nothing left to release.
    await recorder.stopRecording(true)
    refuseStart = false
    await recorder.startRecording('c1')
    const track = streams[1]!.tracks[0]!
    const stop = vi.spyOn(track, 'stop')
    recorders[1]!.ondataavailable?.(bytes(1, 2))
    recorders[1]!.onerror?.({ error: new Error('encoder failed') })
    expect(stop).toHaveBeenCalledOnce()
    expect(recorder.recorder).toMatchObject({ phase: 'idle', error: expect.stringMatching(/recorder failed; nothing was kept/) })
    // Its stop event, and any later data, change nothing.
    recorders[1]!.ondataavailable?.(bytes(3))
    recorders[1]!.onstop?.()
    await recorder.stopRecording(true)
    expect(stop).toHaveBeenCalledOnce()
    expect(staged).toEqual([])
    expect(composer.attachmentsFor('c1')).toEqual([])
  })

  it('a stop the encoder makes on its own keeps the take, as Done does', async () => {
    await recorder.startRecording('c1')
    recorders[0]!.ondataavailable?.(bytes(4, 5))
    recorders[0]!.state = 'inactive'
    recorders[0]!.onstop?.()
    await until(() => staged.length === 1)
    expect(staged[0]!.size).toBe(2)
    expect(streams[0]!.tracks[0]!.stopped).toBe(true)
    expect(composer.attachmentsFor('c1')[0]?.voiceNote).toBe(true)
  })

  it('Done keeps saving until the note is in the tray', async () => {
    let release = (): void => undefined
    holdStaging = new Promise<void>((resolve) => { release = resolve })
    await recorder.startRecording('c1')
    const stopping = recorder.stopRecording(true)
    await until(() => streams[0]!.tracks[0]!.stopped)
    expect(recorder.recorder.phase).toBe('saving')
    expect(composer.attachmentsFor('c1')).toEqual([])
    release()
    await stopping
    expect(recorder.recorder.phase).toBe('idle')
    expect(composer.attachmentsFor('c1')[0]?.voiceNote).toBe(true)
  })

  it('holds the take\'s place in the tray from the start, and gives it back when nothing is kept', async () => {
    perTurn = 1
    await recorder.startRecording('c1')
    // While it records, the message has no room for anything else.
    await composer.addPasted('c1', [new File([new Uint8Array([1])], 'shot.png', { type: 'image/png' })])
    expect(composer.composer.errors.join(' ')).toMatch(/up to 1 attachment per message/)
    await recorder.stopRecording(false)
    // Discarded, the place is free again; kept, the note takes it.
    await recorder.startRecording('c1')
    expect(recorder.recorder.phase).toBe('recording')
    await recorder.stopRecording(true)
    expect(composer.attachmentsFor('c1')).toHaveLength(1)
    // A full message refuses to start a recording that could not be kept, and the microphone is never asked.
    await recorder.startRecording('c1')
    expect(recorder.recorder).toMatchObject({ phase: 'idle', error: expect.stringMatching(/already has 1 attachment.*Remove one/) })
    expect(streams).toHaveLength(2)
    // A failed start gives its place back too.
    composer.removeAttachment('c1', composer.attachmentsFor('c1')[0]!.id)
    refuseStart = true
    await recorder.startRecording('c1')
    refuseStart = false
    await recorder.startRecording('c1')
    expect(recorder.recorder.phase).toBe('recording')
  })

  it('a start cancelled while the microphone is asked gives its place back at once; a late grant is released', async () => {
    perTurn = 1
    holdMedia = true
    const starting = recorder.startRecording('c1')
    await until(() => heldMedia.length === 1)
    await recorder.stopRecording(true)
    // The message has room again before the microphone answers.
    expect(await composer.holdPlace('c1')).toBeNull()
    composer.releasePlace('c1')
    heldMedia[0]!()
    await starting
    expect(streams[0]!.tracks[0]!.stopped).toBe(true)
    expect(await composer.holdPlace('c1')).toBeNull()
  })

  it('a bridge that fails while arming ends the start, with its place given back', async () => {
    perTurn = 1
    armRejects = true
    await expect(recorder.startRecording('c1')).resolves.toBeUndefined()
    expect(recorder.recorder).toMatchObject({ phase: 'idle', error: "Odin couldn't start recording." })
    expect(await composer.holdPlace('c1')).toBeNull()
  })

  it('deleting a conversation ends its recording and drops its unsent notes and their previews', async () => {
    const store = await import('../../src/renderer/src/store')
    const revoke = vi.spyOn(URL, 'revokeObjectURL')
    const deleted = (id: string) => store.applyEvent({ type: 'conversation.deleted', seq: 10, at: '', cursor: '10',
      entity: { kind: 'conversation', id }, payload: { conversation_id: id } })
    // A note in the tray: removed with its preview.
    await recorder.startRecording('c1')
    await recorder.stopRecording(true)
    const preview = composer.attachmentsFor('c1')[0]!.previewUrl
    deleted('c1')
    expect(composer.attachmentsFor('c1')).toEqual([])
    expect(revoke).toHaveBeenCalledWith(preview)
    // A recording for it: ended, nothing kept, the microphone released.
    await recorder.startRecording('c2')
    deleted('c2')
    await until(() => recorder.recorder.phase === 'idle')
    expect(streams[1]!.tracks[0]!.stopped).toBe(true)
    expect(composer.attachmentsFor('c2')).toEqual([])
    // A note still being staged when it is deleted: dropped when it arrives, never shown.
    let release = (): void => undefined
    holdStaging = new Promise<void>((resolve) => { release = resolve })
    await recorder.startRecording('c3')
    const saving = recorder.stopRecording(true)
    await until(() => recorder.recorder.phase === 'saving')
    deleted('c3')
    release()
    await saving
    expect(composer.attachmentsFor('c3')).toEqual([])
    expect(revoke).toHaveBeenCalledTimes(2)
  })

  it('writes durations as m:ss', () => {
    expect(recorder.clock(undefined)).toBe('0:00')
    expect(recorder.clock(-3)).toBe('0:00')
    expect(recorder.clock(42.9)).toBe('0:42')
    expect(recorder.clock(1180)).toBe('19:40')
  })
})
