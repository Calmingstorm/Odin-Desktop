// The record button: one voice note at a time, from the microphone into the composer as an attachment marked as a
// voice note, so Odin takes its speech as the message (as a Discord voice message). The microphone is held only while
// recording: Done, Discard, switching conversations, hiding the window and a failure all release it, and a grant that
// arrives after the start was cancelled is released unused.
import { reactive } from 'vue'
import { odin } from '../bridge'
import { addVoiceNote } from './composer'

/** Odin listens to at most 1,199 seconds of one recording at a time; stop short of it so the take stays whole. */
export const MAX_SECONDS = 1_180
const STOP_WAIT_MS = 2_000

export const recorder = reactive({
  phase: 'idle' as 'idle' | 'starting' | 'recording' | 'saving',
  conversationId: null as string | null,
  elapsed: 0,
  error: ''
})

let stream: MediaStream | null = null
let media: MediaRecorder | null = null
let chunks: Blob[] = []
let startedAt = 0
let timer: ReturnType<typeof setInterval> | undefined
// Each start's own number: a start cancelled while it waits for the microphone drops what it is given.
let attempt = 0
let listening = false

function listen(): void {
  if (listening) return
  listening = true
  odin.onRecordingStop(() => {
    void stopRecording(true)
  })
}

function release(): void {
  for (const track of stream?.getTracks() ?? []) track.stop()
  stream = null
  if (timer !== undefined) clearInterval(timer)
  timer = undefined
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
  const armed = await odin.armMicrophone()
  if (mine !== attempt) return
  if (!armed.ok || !armed.result.granted) {
    Object.assign(recorder, { phase: 'idle', conversationId: null })
    recorder.error = armed.ok ? 'Microphone access is off for Odin. Turn it on in your system settings to record.' : armed.error.message
    return
  }
  let captured: MediaStream
  try {
    captured = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      video: false
    })
  } catch (error) {
    if (mine === attempt) {
      Object.assign(recorder, { phase: 'idle', conversationId: null })
      recorder.error = microphoneError(error)
    }
    return
  }
  if (mine !== attempt) {
    for (const track of captured.getTracks()) track.stop()
    return
  }
  stream = captured
  let created: MediaRecorder
  try {
    const type = MediaRecorder.isTypeSupported('audio/webm;codecs=opus') ? 'audio/webm;codecs=opus' : 'audio/webm'
    created = new MediaRecorder(captured, { mimeType: type, audioBitsPerSecond: 48_000 })
  } catch {
    release()
    Object.assign(recorder, { phase: 'idle', conversationId: null })
    recorder.error = "Recording isn't available here."
    return
  }
  media = created
  chunks = []
  created.ondataavailable = (event: BlobEvent) => {
    if (event.data.size) chunks.push(event.data)
  }
  // An unplugged microphone ends its track: keep what was recorded.
  for (const track of captured.getAudioTracks()) track.onended = () => void stopRecording(true)
  created.start(1_000)
  startedAt = performance.now()
  recorder.phase = 'recording'
  timer = setInterval(() => {
    recorder.elapsed = (performance.now() - startedAt) / 1_000
    if (recorder.elapsed >= MAX_SECONDS) void stopRecording(true)
  }, 250)
}

/** Ends the recording: `keep` adds the take to its conversation's composer as a voice note; otherwise it is dropped. */
export async function stopRecording(keep: boolean): Promise<void> {
  if (recorder.phase === 'starting') {
    attempt += 1
    Object.assign(recorder, { phase: 'idle', conversationId: null, elapsed: 0 })
    return
  }
  if (recorder.phase !== 'recording' || !media) return
  recorder.phase = 'saving'
  const current = media
  media = null
  const seconds = (performance.now() - startedAt) / 1_000
  // The recorder's last data comes before its stop event; a recorder that never reports stopping is not waited on.
  await new Promise<void>((resolve) => {
    const done = setTimeout(resolve, STOP_WAIT_MS)
    current.onstop = () => {
      clearTimeout(done)
      resolve()
    }
    try {
      current.stop()
    } catch {
      clearTimeout(done)
      resolve()
    }
  })
  release()
  const take = new Blob(chunks, { type: 'audio/webm' })
  chunks = []
  const conversationId = recorder.conversationId
  Object.assign(recorder, { phase: 'idle', conversationId: null, elapsed: 0 })
  if (keep && conversationId && take.size) await addVoiceNote(conversationId, take, Math.max(1, Math.round(seconds)))
}

/** m:ss for the timer and the voice note's label. */
export function clock(seconds: number | undefined): string {
  const whole = Math.max(0, Math.floor(seconds ?? 0))
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`
}
