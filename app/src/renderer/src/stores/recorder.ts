// The record button: one voice note at a time, from the microphone into the composer as an attachment marked as a
// voice note, so Odin takes its speech as the message (as a Discord voice message). The microphone is held only while
// recording: Done, Discard, switching conversations, hiding the window and a failure all release it, and a grant that
// arrives after the start was cancelled is released unused. Each take has its own microphone, encoder and buffer, and
// ends once, by one path: whatever its old encoder or track reports afterwards changes nothing, in this take or the
// next. Its place in the tray is held from the start, so a long recording is never lost to a full tray at Done.
import { reactive } from 'vue'
import { odin } from '../bridge'
import { addVoiceNote, holdPlace, releasePlace } from './composer'

/** Odin listens to at most 1,199 seconds of one recording at a time; stop short of it so the take stays whole. */
export const MAX_SECONDS = 1_180
const STOP_WAIT_MS = 2_000

export const recorder = reactive({
  phase: 'idle' as 'idle' | 'starting' | 'recording' | 'saving',
  conversationId: null as string | null,
  elapsed: 0,
  error: ''
})

/** One recording, from its start to its end. */
interface Take {
  conversationId: string
  stream: MediaStream
  media: MediaRecorder | null
  chunks: Blob[]
  startedAt: number
  timer: ReturnType<typeof setInterval> | undefined
  /** The take has ended: nothing it reports later is kept or acted on. */
  over: boolean
  /** Its place in its conversation's tray. */
  place: Place
  /** Ends the wait for the encoder's stop event, while one runs. */
  stopped: () => void
}

/** A start's hold on its tray place, given back once: released, or handed to the note that takes it. */
interface Place {
  release(): void
  handOff(): void
}

function hold(conversationId: string): Place {
  let held = true
  return {
    release: () => {
      if (!held) return
      held = false
      releasePlace(conversationId)
    },
    handOff: () => {
      held = false
    }
  }
}

let take: Take | null = null
// Each start's own number: a start cancelled while it waits for the microphone drops what it is given.
let attempt = 0
// The start still waiting for the microphone: stopping it gives its place back at once.
let pending: { attempt: number; place: Place } | null = null
let listening = false

function listen(): void {
  if (listening) return
  listening = true
  odin.onRecordingStop(() => {
    void stopRecording(true)
  })
}

/** Ends a take, once: the microphone is released and the timer stops. Returns what it recorded. */
function retire(t: Take): Blob {
  if (!t.over) {
    t.over = true
    for (const track of t.stream.getTracks()) track.stop()
    if (t.timer !== undefined) clearInterval(t.timer)
    t.timer = undefined
  }
  if (take === t) take = null
  const recorded = new Blob(t.chunks, { type: 'audio/webm' })
  t.chunks = []
  return recorded
}

/** A take that failed: nothing of it is kept, and the reason is shown. */
function fail(t: Take, message: string): void {
  if (t.over) return
  retire(t)
  t.place.release()
  Object.assign(recorder, { phase: 'idle', conversationId: null, elapsed: 0, error: message })
}

function microphoneError(error: unknown): string {
  const name = (error as { name?: unknown } | null)?.name
  if (name === 'NotAllowedError' || name === 'SecurityError') {
    return "Odin couldn't use the microphone: access was refused. Check your system's microphone settings."
  }
  if (name === 'NotFoundError' || name === 'OverconstrainedError') return 'No microphone was found.'
  if (name === 'NotReadableError') return 'The microphone is in use by another app or unavailable.'
  return "Odin couldn't start recording."
}

export async function startRecording(conversationId: string): Promise<void> {
  listen()
  if (recorder.phase !== 'idle') return
  const mine = ++attempt
  Object.assign(recorder, { phase: 'starting', conversationId, elapsed: 0, error: '' })
  const refused = await holdPlace(conversationId)
  if (refused !== null) {
    if (mine === attempt) Object.assign(recorder, { phase: 'idle', conversationId: null, error: refused })
    return
  }
  // From here the place is held: every way out before the take exists gives it back, once.
  const place = hold(conversationId)
  if (mine !== attempt) return place.release()
  pending = { attempt: mine, place }
  const giveUp = (error?: string): void => {
    place.release()
    if (pending?.attempt === mine) pending = null
    if (error === undefined || mine !== attempt) return
    Object.assign(recorder, { phase: 'idle', conversationId: null, error })
  }
  let armed: Awaited<ReturnType<typeof odin.armMicrophone>>
  try {
    armed = await odin.armMicrophone()
  } catch {
    // The bridge itself failed, not a refusal: the start ends as any failure does.
    return giveUp("Odin couldn't start recording.")
  }
  if (mine !== attempt) return giveUp()
  if (!armed.ok || !armed.result.granted) {
    return giveUp(armed.ok ? 'Microphone access is off for Odin. Turn it on in your system settings to record.' : armed.error.message)
  }
  let captured: MediaStream
  try {
    captured = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      video: false
    })
  } catch (error) {
    return giveUp(microphoneError(error))
  }
  if (mine !== attempt) {
    // Granted after the start was cancelled: released unused.
    for (const track of captured.getTracks()) track.stop()
    return giveUp()
  }
  pending = null
  const t: Take = {
    conversationId, stream: captured, media: null, chunks: [], startedAt: 0, timer: undefined, over: false,
    place, stopped: () => {}
  }
  take = t
  let created: MediaRecorder
  try {
    const type = MediaRecorder.isTypeSupported('audio/webm;codecs=opus') ? 'audio/webm;codecs=opus' : 'audio/webm'
    created = new MediaRecorder(captured, { mimeType: type, audioBitsPerSecond: 48_000 })
  } catch {
    return fail(t, "Recording isn't available here.")
  }
  t.media = created
  // Every way the encoder can end is handled before it starts, for this take only.
  created.ondataavailable = (event: BlobEvent) => {
    if (!t.over && event.data.size) t.chunks.push(event.data)
  }
  created.onerror = () => fail(t, 'Recording stopped because the recorder failed; nothing was kept.')
  created.onstop = () => {
    t.stopped()
    // A stop nobody asked for (the microphone went away): keep what was recorded, as Done does.
    if (!t.over && take === t && recorder.phase === 'recording') void stopRecording(true)
  }
  // An unplugged microphone ends its track: keep what was recorded.
  for (const track of captured.getAudioTracks()) {
    track.onended = () => {
      if (!t.over && take === t && recorder.phase === 'recording') void stopRecording(true)
    }
  }
  try {
    created.start(1_000)
  } catch {
    return fail(t, "Odin couldn't start recording.")
  }
  t.startedAt = performance.now()
  recorder.phase = 'recording'
  t.timer = setInterval(() => {
    if (t.over) return
    recorder.elapsed = (performance.now() - t.startedAt) / 1_000
    if (recorder.elapsed >= MAX_SECONDS) void stopRecording(true)
  }, 250)
}

/**
 * Ends the recording: `keep` adds the take to its conversation's composer as a voice note; otherwise it is dropped.
 * Saving lasts until the note is in the tray (or couldn't be put there), so nothing is sent without it.
 */
export async function stopRecording(keep: boolean): Promise<void> {
  if (recorder.phase === 'starting') {
    attempt += 1
    // Its place goes back now; whatever the microphone grants it later is released unused.
    pending?.place.release()
    pending = null
    Object.assign(recorder, { phase: 'idle', conversationId: null, elapsed: 0 })
    return
  }
  const t = take
  if (recorder.phase !== 'recording' || !t || t.over) return
  recorder.phase = 'saving'
  const media = t.media
  t.media = null
  const seconds = (performance.now() - t.startedAt) / 1_000
  // The encoder's last data comes before its stop event; one that never reports stopping is not waited on.
  if (media && media.state !== 'inactive') {
    await new Promise<void>((resolve) => {
      const done = setTimeout(resolve, STOP_WAIT_MS)
      t.stopped = () => {
        clearTimeout(done)
        resolve()
      }
      try {
        media.stop()
      } catch {
        clearTimeout(done)
        resolve()
      }
    })
  }
  // It failed while stopping: that failure was reported, and nothing is kept.
  if (t.over) return
  const recorded = retire(t)
  if (!keep || !recorded.size) {
    t.place.release()
    Object.assign(recorder, { phase: 'idle', conversationId: null, elapsed: 0 })
    return
  }
  t.place.handOff() // the place goes with the note: addVoiceNote gives it back once the note is in the tray
  try {
    await addVoiceNote(t.conversationId, recorded, Math.max(1, Math.round(seconds)))
  } finally {
    Object.assign(recorder, { phase: 'idle', conversationId: null, elapsed: 0 })
  }
}

/** Its conversation was deleted: a recording or a start for it ends, and nothing of it is kept. */
export function forgetRecording(conversationId: string): void {
  if (recorder.conversationId === conversationId) void stopRecording(false)
}

/** m:ss for the timer and the voice note's label. */
export function clock(seconds: number | undefined): string {
  const whole = Math.max(0, Math.floor(seconds ?? 0))
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`
}
