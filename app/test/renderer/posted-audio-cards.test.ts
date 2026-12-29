import { afterEach, expect, it, vi } from 'vitest'
import FileCard from '../../src/renderer/src/components/FileCard.vue'
import { flush, mount, type Mounted } from './component-host'

let view: Mounted | undefined
afterEach(() => {
  view?.unmount()
  view = undefined
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

// Retained names need not identify the format. In particular FLAC can be .bin,
// and a WebM file can carry audio or video. Use the posted descriptor, not the name.
it.each([
  ['audio/wav', 'wav'], ['audio/mpeg', 'mp3'], ['audio/ogg', 'ogg'], ['audio/webm', 'webm'],
  ['audio/flac', 'bin'], ['audio/mp4', 'm4a'], ['audio/webm; codecs=opus', 'webm'], ['video/webm', 'webm']
])('offers the right controls and Save as for %s', async (mime, suffix) => {
  const api = {
    fetchArtifact: vi.fn().mockResolvedValue({ ok: true, result: { data: new Uint8Array([0]) } }),
    saveArtifact: vi.fn().mockResolvedValue({ ok: true, result: { saved: true } })
  }
  vi.stubGlobal('window', { odin: api })
  vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:fixture')
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  const name = `retained-00000001-1.${suffix}`
  const artifact = { ref: 'fixture', name, mime, size: 34, kind: 'file', available: true }
  view = mount(FileCard, { artifact })
  await flush()
  if (mime === 'video/webm') {
    expect(view.root.find('audio')).toBeUndefined()
    expect(api.fetchArtifact).not.toHaveBeenCalled()
  } else {
    expect(view.root.find('audio')?.props).toMatchObject({ controls: '', src: 'blob:fixture' })
    expect(api.fetchArtifact).toHaveBeenCalledExactlyOnceWith('fixture', 'audio')
  }
  await view.root.button('Save as…').fire('click')
  await flush()
  expect(api.saveArtifact).toHaveBeenCalledExactlyOnceWith({ ref: 'fixture', name })
})
