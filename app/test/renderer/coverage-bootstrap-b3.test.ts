import { afterEach, expect, it, vi } from 'vitest'

afterEach(() => vi.unstubAllGlobals())

it('mounts the renderer shell at the owned root', async () => {
  const mount = vi.fn()
  const createApp = vi.fn(() => ({ mount }))
  const shell = { name: 'inert-shell' }
  vi.doMock('vue', async () => ({ ...await vi.importActual<typeof import('vue')>('vue'), createApp }))
  vi.doMock('../../src/renderer/src/store', () => ({ state: { dark: true } }))
  vi.doMock('../../src/renderer/src/App.vue', () => ({ default: shell }))
  const { nextTick } = await import('vue')
  const { collection, presets } = await import('../../src/renderer/src/themes')
  collection.value.dark = 'fjord'
  const style = { setProperty: vi.fn(), removeProperty: vi.fn() }
  vi.stubGlobal('document', { documentElement: { style } })
  await import('../../src/renderer/src/main')
  expect(createApp).toHaveBeenCalledWith(shell)
  expect(mount).toHaveBeenCalledWith('#app')
  expect(style.setProperty).toHaveBeenCalledWith('--accent', presets.dark.find(t => t.id === 'fjord')!.accent)
  collection.value.dark = 'odin'
  await nextTick()
  expect(style.removeProperty).toHaveBeenCalledWith('--accent')
})
