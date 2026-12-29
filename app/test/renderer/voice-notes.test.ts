// Voice notes in the window: the record button and its recording bar, a voice note in the tray, and how each audio
// attachment of a sent message was heard (request.audio_receipts).
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { ArtifactRef, AudioReceipt, Message as ChatMessage } from '../../src/shared/api'
import { flush, mount, type Mounted } from './component-host'

vi.mock('../../src/renderer/src/markdown', () => ({ renderMarkdown: (text: string) => `<p>${text}</p>` }))
vi.mock('../../src/renderer/src/artifacts', () => ({
  showsInline: (a: ArtifactRef) => a.kind === 'image' && a.available,
  images: { acquire: () => ({ url: Promise.resolve('blob:fixture'), release: vi.fn() }), invalidate: vi.fn() }
}))
vi.mock('../../src/renderer/src/components/FileCard.vue', () => ({ default: { render: () => null } }))
vi.mock('../../src/renderer/src/components/ReportViewer.vue', () => ({ default: { render: () => null } }))

let mounted: Mounted | undefined
afterEach(() => {
  mounted?.unmount()
  mounted = undefined
  vi.unstubAllGlobals()
  vi.resetModules()
})

const sent = (patch: Partial<ChatMessage> = {}): ChatMessage => ({
  id: 'm1', role: 'user', text: '', created_at: '2026-12-13T12:00:00Z',
  attachments: [
    { ref: 'a1', name: 'Voice note 2026-12-13 12.00.00.webm', mime: 'audio/webm', size: 2048, voice_note: true },
    { ref: 'a2', name: 'song.mp3', mime: 'audio/mpeg', size: 4096 },
    { ref: 'a3', name: 'long.wav', mime: 'audio/wav', size: 8192 },
    { ref: 'a4', name: 'later.flac', mime: 'audio/flac', size: 1024 },
    { ref: 'a5', name: 'notes.txt', mime: 'text/plain', size: 10 }
  ],
  ...patch
})

describe('a sent message shows how its audio was heard', () => {
  it('names a voice note and gives each receipt its own words; other attachments stay as they were', async () => {
    const Message = (await import('../../src/renderer/src/components/Message.vue')).default
    const audio: AudioReceipt[] = [
      { index: 0, filename: 'Voice note.webm', status: 'sent', duration_s: 4, start_s: 0, end_s: 4 },
      { index: 1, filename: 'song.mp3', status: 'unavailable', reason: 'Audio is unsupported or damaged.' },
      { index: 2, filename: 'long.wav', status: 'sent', duration_s: 1500, start_s: 0, end_s: 1199, deferred_start_s: 1199 },
      { index: 3, filename: 'later.flac', status: 'deferred' }
    ]
    mounted = mount(Message, { message: sent(), conversationId: 'chat', audio })
    await flush()
    const items = mounted.root.findAll((n) => n.tag === 'li').map((n) => n.textContent().trim())
    expect(items).toEqual([
      'Voice note · 2 KB · heard',
      'song.mp3 · 4 KB · not heard: Audio is unsupported or damaged.',
      'long.wav · 8 KB · heard to 19:59, the rest can follow',
      'later.flac · 1 KB · kept to listen to later',
      'notes.txt · 10 B'
    ])
    mounted.unmount()
    mounted = mount(Message, { message: sent(), conversationId: 'chat', audio: [{ index: 1, filename: 'song.mp3', status: 'unavailable' }] })
    await flush()
    expect(mounted.root.findAll((n) => n.tag === 'li')[1]!.textContent()).toContain('song.mp3 · 4 KB · not heard')
    // A send whose outcome was lost is neither heard nor "not heard".
    mounted.unmount()
    mounted = mount(Message, { message: sent(), conversationId: 'chat', audio: [{ index: 1, filename: 'song.mp3', status: 'unknown' }] })
    await flush()
    expect(mounted.root.findAll((n) => n.tag === 'li')[1]!.textContent()).toContain('song.mp3 · 4 KB · delivery unknown')
  })
})

describe('the tray shows a voice note', () => {
  it('as a voice note with a player and no knowledge choice; a file keeps its choice', async () => {
    const Tray = (await import('../../src/renderer/src/components/AttachmentTray.vue')).default
    mounted = mount(Tray, {
      items: [
        { id: 'v', name: 'Voice note.webm', size: 2048, mime: 'audio/webm', previewUrl: 'blob:take', status: 'ready', sent: 2048,
          ref: 'r1', addToKnowledge: false, voiceNote: true, seconds: 42 },
        { id: 'f', name: 'notes.txt', size: 10, mime: 'text/plain', status: 'ready', sent: 10, ref: 'r2', addToKnowledge: false }
      ]
    })
    await flush()
    const [voice, file] = mounted.root.findAll((n) => n.tag === 'li')
    expect(voice!.textContent()).toContain('Voice note · 0:42')
    expect(voice!.find('audio')!.props).toMatchObject({ src: 'blob:take', 'aria-label': 'Play the voice note, 0:42', controls: '' })
    expect(voice!.find('input')).toBeUndefined()
    expect(file!.find('audio')).toBeUndefined()
    expect(file!.find('input')!.props['aria-label']).toBe('Add notes.txt to knowledge')
  })
})

describe('the record button in the composer', () => {
  it.each(['recovered', 'unconfirmed'])('retries a disconnected upload only by choice, preserving the player, bytes and caption without sending: %s', async (outcome) => {
    const submit = vi.fn()
    const data: Uint8Array[] = []
    const uploadAttachment = vi.fn().mockResolvedValueOnce({ ok: false, error: {
      code: 'not_connected', disposition: 'not_dispatched', message: 'Offline'
    } })
    if (outcome === 'recovered') uploadAttachment.mockResolvedValueOnce({ ok: true, result: { ref: 'recovered' } })
    else uploadAttachment.mockRejectedValueOnce(new Error('Bridge closed'))
    const cancelAttachment = vi.fn()
    vi.stubGlobal('window', { odin: {
      submit, uploadAttachment, cancelAttachment, onAttachmentProgress: () => () => undefined,
      getDraft: async () => ({ ok: true, result: { text: 'caption' } }),
      attachBytes: async (p: { name: string; mime: string; data: Uint8Array }) => {
        data.push(p.data)
        return { ok: true, result: { id: `take-${data.length}`, name: p.name, mime: p.mime, size: p.data.length } }
      }
    }, addEventListener() {} })
    vi.stubGlobal('document', { activeElement: null, addEventListener() {}, visibilityState: 'hidden', hasFocus: () => false })
    const Composer = (await import('../../src/renderer/src/components/Composer.vue')).default
    const { state } = await import('../../src/renderer/src/store')
    const { addVoiceNote, box, readyAttachments, removeSent } = await import('../../src/renderer/src/stores/composer')
    state.app.link = 'reconnecting'
    state.activeId = 'c1'
    state.views.c1 = { status: 'ready', hasData: true, epoch: state.recoveryEpoch, loadEpoch: state.recoveryEpoch, watermark: 0, loadToken: 0,
      held: [], messages: [], hasMore: false, loadingOlder: false, running: null, queued: [], recent: [], unresolved: [], tools: {}, controls: {} }
    mounted = mount(Composer)
    await addVoiceNote('c1', new Blob(['take']), 4)
    await flush()
    const preview = mounted.root.find('audio')!.props.src
    expect(mounted.root.button('Retry voice note upload').props.disabled).toBe(true)
    expect(mounted.root.textContent()).not.toContain('Remove the attachment')
    state.app.link = 'ready'
    await flush()
    const retry = mounted.root.button('Retry voice note upload')
    expect(retry.props).toMatchObject({ type: 'button', disabled: false })
    expect(mounted.root.named('Send').props.disabled).toBe(true)
    expect(uploadAttachment).toHaveBeenCalledOnce()
    await retry.fire('click')
    await vi.waitFor(() => expect(uploadAttachment).toHaveBeenCalledTimes(2))
    await flush()
    expect(data).toHaveLength(2)
    expect(data[1]).toEqual(data[0])
    expect(uploadAttachment).toHaveBeenLastCalledWith({ id: 'take-2', conversation_id: 'c1' })
    expect(mounted.root.find('audio')!.props.src).toBe(preview)
    expect(box.text).toBe('caption')
    expect(submit).not.toHaveBeenCalled()
    if (outcome === 'recovered') {
      expect(readyAttachments('c1')).toEqual([{ ref: 'recovered', add_to_knowledge: false, voice_note: true }])
      expect(mounted.root.named('Send').props.disabled).toBe(false)
      removeSent('c1', ['take-2'])
    } else {
      expect(mounted.root.textContent()).toContain("Couldn't confirm the upload.")
      expect(mounted.root.textContent()).toContain('Your recording is still in this window. Nothing was sent.')
      expect(mounted.root.textContent()).not.toContain('Retry voice note upload')
      expect(readyAttachments('c1')).toBeNull()
      expect(mounted.root.named('Send').props.disabled).toBe(true)
      const remove = mounted.root.findAll((n) => n.tag === 'button' && String(n.props['aria-label']).startsWith('Remove Voice note '))[0]!
      await remove.fire('click', { currentTarget: { closest: () => null } })
      await flush()
      expect(cancelAttachment).toHaveBeenCalledExactlyOnceWith('take-2')
      expect(mounted.root.find('audio')).toBeUndefined()
      expect(mounted.root.named('Send').props.disabled).toBe(false)
      expect(box.text).toBe('caption')
      expect(submit).not.toHaveBeenCalled()
    }
  })

  it('starts a recording, shows its bar while recording, and holds Send until it is done', async () => {
    const arm = vi.fn(async () => ({ ok: true, result: { granted: false } }))
    vi.stubGlobal('window', {
      odin: { getDraft: vi.fn(async () => ({ ok: true, result: { text: 'hello' } })), armMicrophone: arm, onRecordingStop: () => () => undefined },
      addEventListener() {}
    })
    vi.stubGlobal('document', { activeElement: null, addEventListener() {}, visibilityState: 'hidden', hasFocus: () => false })
    const Composer = (await import('../../src/renderer/src/components/Composer.vue')).default
    const { state } = await import('../../src/renderer/src/store')
    const { recorder } = await import('../../src/renderer/src/stores/recorder')
    state.app.link = 'ready'
    state.activeId = 'c1'
    state.views.c1 = { status: 'ready', hasData: true, epoch: state.recoveryEpoch, loadEpoch: state.recoveryEpoch, watermark: 0, loadToken: 0,
      held: [], messages: [], hasMore: false, loadingOlder: false, running: null, queued: [], recent: [], unresolved: [], tools: {}, controls: {} }
    mounted = mount(Composer)
    await flush()
    const record = mounted.root.named('Record a voice note')
    expect(record.props.disabled).toBe(false)
    await record.fire('click')
    await flush()
    expect(arm).toHaveBeenCalledTimes(1)
    expect(recorder.error).toMatch(/access is off/)
    expect(mounted.root.textContent()).toContain('Microphone access is off')

    // While recording (the microphone is a fake here, so the phase is set directly), the bar replaces the button.
    recorder.error = ''
    Object.assign(recorder, { phase: 'recording', conversationId: 'c1', elapsed: 75 })
    await flush()
    expect(mounted.root.findAll((n) => n.props['aria-label'] === 'Record a voice note')).toEqual([])
    expect(mounted.root.textContent()).toContain('1:15')
    expect(mounted.root.textContent()).toContain('of 19:40')
    expect(mounted.root.button('Done').props.disabled).toBe(false)
    expect(mounted.root.button('Discard').props.disabled).toBe(false)
    expect(mounted.setup.canSend).toBe(false)
    recorder.phase = 'saving'
    await flush()
    expect(mounted.root.button('Done').props.disabled).toBe(true)
    expect(mounted.root.button('Discard').props.disabled).toBe(true)
    recorder.phase = 'starting'
    await flush()
    expect(mounted.root.named('Starting the microphone…').props.disabled).toBe(true)
    Object.assign(recorder, { phase: 'idle', conversationId: null, elapsed: 0 })
  })
})

describe('receipts reach the store', () => {
  it('keeps the latest receipts for the message they name, and ignores a malformed event', async () => {
    vi.stubGlobal('window', { odin: {}, addEventListener() {} })
    const { applyEvent, state } = await import('../../src/renderer/src/store')
    const receipts: AudioReceipt[] = [{ index: 0, filename: 'note.webm', status: 'sent' }]
    applyEvent({ seq: 5, type: 'request.audio_receipts', at: '2026-12-13T12:00:00Z',
      payload: { conversation_id: 'c9', request_id: 'r1', message_id: 'm9', receipts } } as never)
    expect(state.audio.m9).toEqual(receipts)
    applyEvent({ seq: 6, type: 'request.audio_receipts', at: '2026-12-13T12:00:01Z',
      payload: { conversation_id: 'c9', request_id: 'r1', message_id: 'm9', receipts: 'not a list' } } as never)
    expect(state.audio.m9).toEqual(receipts)
  })
})
