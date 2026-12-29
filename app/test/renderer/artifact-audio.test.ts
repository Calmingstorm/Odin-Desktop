import { reactive } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { INLINE_AUDIO_BYTES, type ArtifactRef } from '../../src/shared/api'
import FileCard from '../../src/renderer/src/components/FileCard.vue'
import Message from '../../src/renderer/src/components/Message.vue'
import { flush, mount, type Mounted } from './component-host'

const clip: ArtifactRef = {
  ref: 'posted', name: 'Soft rain.wav', mime: 'audio/wav', size: 34_560_044, kind: 'file', available: true
}
const bytes = { ok: true, result: { data: new Uint8Array([82, 73, 70, 70]) } }
const api = { fetchArtifact: vi.fn(), saveArtifact: vi.fn() }
let view: Mounted | undefined

beforeEach(() => {
  vi.stubGlobal('window', { odin: api })
  vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:clip')
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  api.fetchArtifact.mockResolvedValue(bytes)
  api.saveArtifact.mockResolvedValue({ ok: true, result: { saved: true } })
})

afterEach(() => {
  view?.unmount()
  view = undefined
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

describe('posted audio in chat', () => {
  it.each(['audio/wav', 'audio/x-wav'])('shows named native controls without autoplay and keeps Save as for %s', async (mime) => {
    const message = { id: 'note', role: 'notice', author: 'odin', request_id: 'order', text: '',
      created_at: '2026-10-08T12:00:00Z', artifacts: [{ ...clip, mime }] }
    view = mount(Message, { conversationId: 'chat', message })
    await flush()
    expect(api.fetchArtifact).toHaveBeenCalledExactlyOnceWith('posted', 'audio')
    const player = view.root.find('audio')!
    expect(player.props).toMatchObject({ controls: '', src: 'blob:clip', preload: 'metadata', 'aria-label': 'Play Soft rain.wav' })
    expect(player.props.autoplay).toBeUndefined()
    const blob = vi.mocked(URL.createObjectURL).mock.calls[0]![0] as Blob
    expect(blob.type).toBe('audio/wav')
    expect(new Uint8Array(await blob.arrayBuffer())).toEqual(bytes.result.data)
    const stopPropagation = vi.fn()
    player.fire('keydown', { key: 'End', stopPropagation })
    player.fire('keydown', { key: 'Tab', stopPropagation })
    expect(stopPropagation).toHaveBeenCalledOnce()
    await view.root.named('Save as… Soft rain.wav').fire('click')
    await flush()
    expect(api.saveArtifact).toHaveBeenCalledExactlyOnceWith({ ref: clip.ref, name: clip.name })
    expect(view.root.textContent()).toContain('Saved Soft rain.wav.')
    expect(view.root.find('audio')).toBe(player)
  })

  it('waits for a visible card, then stops playback and releases its URL when the file disappears', async () => {
    let visible!: (entries: { isIntersecting: boolean }[]) => void
    const disconnect = vi.fn()
    vi.stubGlobal('IntersectionObserver', class {
      constructor(callback: typeof visible) { visible = callback }
      observe = vi.fn()
      disconnect = disconnect
    })
    const artifact = reactive({ ...clip })
    view = mount(FileCard, { artifact })
    visible([{ isIntersecting: false }])
    expect(api.fetchArtifact).not.toHaveBeenCalled()
    visible([{ isIntersecting: true }])
    await flush()
    expect(disconnect).toHaveBeenCalledOnce()
    const pause = vi.fn()
    Object.assign(view.root.find('audio')!, { pause })
    artifact.available = false
    await flush()
    expect(view.root.find('audio')).toBeUndefined()
    expect(pause).toHaveBeenCalledOnce()
    expect(URL.revokeObjectURL).toHaveBeenCalledExactlyOnceWith('blob:clip')
    expect(view.root.textContent()).toContain('No longer available')
  })

  it('ignores a late reply after leaving the chat', async () => {
    let finish!: (value: typeof bytes) => void
    api.fetchArtifact.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve }))
    view = mount(FileCard, { artifact: clip })
    view.unmount()
    view = undefined
    finish(bytes)
    await flush()
    expect(URL.createObjectURL).not.toHaveBeenCalled()
  })

  it.each(['read', 'bridge', 'decode'])('falls back to the file actions after a %s error', async (reason) => {
    if (reason === 'read') api.fetchArtifact.mockResolvedValueOnce({ ok: false })
    if (reason === 'bridge') api.fetchArtifact.mockRejectedValueOnce(new Error('offline'))
    view = mount(FileCard, { artifact: clip })
    await flush()
    if (reason === 'decode') {
      view.root.find('audio')!.fire('error')
      await flush()
      expect(URL.revokeObjectURL).toHaveBeenCalledExactlyOnceWith('blob:clip')
    }
    expect(view.root.find('audio')).toBeUndefined()
    expect(view.root.findAll((n) => n.props.role === 'status' && n.textContent().includes('Can’t play Soft rain.wav'))).toHaveLength(1)
    await view.root.button('Save as…').fire('click')
    expect(api.saveArtifact).toHaveBeenCalledOnce()
  })

  it.each([{ mime: 'text/plain' }, { available: false }, { size: INLINE_AUDIO_BYTES + 1 }, { size: 0 }])(
    'does not fetch a non-playable file: %j', async (patch) => {
      view = mount(FileCard, { artifact: { ...clip, ...patch } })
      await flush()
      expect(view.root.find('audio')).toBeUndefined()
      expect(api.fetchArtifact).not.toHaveBeenCalled()
    }
  )
})
