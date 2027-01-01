import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { flush } from './component-host'

const old = new Map<string, string>()
const getItem = vi.fn((key: string) => old.get(key) ?? null)
const removeItem = vi.fn((key: string) => old.delete(key))
const write = vi.fn(async (_key: string, _value: string) => ({ ok: true }))
let profile: Record<string, string>

beforeEach(() => {
  vi.resetModules()
  vi.clearAllMocks()
  old.clear()
  profile = {}
  vi.stubGlobal('window', { localStorage: { getItem, removeItem }, odin: { viewPreferences: profile, setViewPreference: write } })
})
afterEach(() => { vi.unstubAllGlobals() })

const folder = { id: 'f', name: 'Work', tint: 'Sage', expanded: false }
const library = JSON.stringify({ folders: [folder], pins: ['one'], membership: { two: 'f' } })
const themes = JSON.stringify({ dark: 'fjord', light: 'grove', custom: [] })

it('starts with the profile choices, including an empty caption, without consulting browser storage', async () => {
  Object.assign(profile, { library, themes, enter: 'queue', revealUpdates: 'false', captions: '' })
  old.set('odin.activity.captions.v1', 'Stale')
  const chat = await import('../../src/renderer/src/library')
  const palette = await import('../../src/renderer/src/themes')
  const activity = await import('../../src/renderer/src/activity-preferences')
  const shortcuts = await import('../../src/renderer/src/composer-shortcuts')
  expect(chat.library).toEqual(JSON.parse(library))
  expect(palette.activeTheme('dark').id).toBe('fjord')
  expect(palette.activeTheme('light').id).toBe('grove')
  expect(activity.revealUpdates.value).toBe(false)
  expect(activity.workingCaption('turn')).toBe('')
  expect(shortcuts.enterMode.value).toBe('queue')
  expect(await shortcuts.saveEnterMode('unknown')).toBe(false)
  expect(getItem).not.toHaveBeenCalled()
  expect(write).not.toHaveBeenCalled()
})

it('takes over each missing preference once and leaves unrelated browser data alone', async () => {
  old.set('odin.chat-library.v1', library)
  old.set('odin.themes.v1', themes)
  old.set('odin.composer.enter', 'queue')
  old.set('odin.activity.showUpdatesWhileRunning', 'false')
  old.set('odin.activity.captions.v1', '')
  old.set('unrelated', 'untouched')
  await import('../../src/renderer/src/library')
  await import('../../src/renderer/src/themes')
  await import('../../src/renderer/src/composer-shortcuts')
  await import('../../src/renderer/src/activity-preferences')
  await flush()
  expect(write).toHaveBeenCalledTimes(5)
  expect(Object.fromEntries(write.mock.calls)).toEqual({ library, themes, enter: 'queue', revealUpdates: 'false', captions: '' })
  expect([...old]).toEqual([['unrelated', 'untouched']])
})

it('uses the old value immediately, waits for migration, then saves every edit in order', async () => {
  old.set('odin.activity.captions.v1', 'Original')
  let finish!: (reply: { ok: boolean }) => void
  write.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  const { workingCaptions, saveCaptions, captionStatus } = await import('../../src/renderer/src/activity-preferences')
  expect(workingCaptions.value).toBe('Original')
  const first = saveCaptions('A')
  const second = saveCaptions('AB')
  await flush()
  expect(write).toHaveBeenCalledExactlyOnceWith('captions', 'Original')
  expect(removeItem).not.toHaveBeenCalled()
  expect(workingCaptions.value).toBe('AB')
  finish({ ok: true })
  expect(await Promise.all([first, second])).toEqual([true, true])
  expect(write.mock.calls.map(([, value]) => value)).toEqual(['Original', 'A', 'AB'])
  expect(removeItem).toHaveBeenCalledExactlyOnceWith('odin.activity.captions.v1')
  expect(captionStatus.value).toBe('saved')
})

it('retains the only copy after failed migration and removes it after a successful edit', async () => {
  old.set('odin.composer.enter', 'queue')
  write.mockResolvedValueOnce({ ok: false })
  const { enterMode, enterStatus, saveEnterMode } = await import('../../src/renderer/src/composer-shortcuts')
  await flush()
  expect(enterMode.value).toBe('queue')
  expect(enterStatus.value).toBe('failed')
  expect(old.get('odin.composer.enter')).toBe('queue')
  expect(await saveEnterMode('steer')).toBe(true)
  expect(old.size).toBe(0)
  expect(enterMode.value).toBe('steer')
})

it('keeps the existing validation and defaults for invalid or unavailable preferences', async () => {
  profile.library = 'not JSON'
  profile.enter = 'unknown'
  getItem.mockImplementationOnce(() => { throw Error('unavailable') })
  expect((await import('../../src/renderer/src/library')).library).toEqual({ folders: [], pins: [], membership: {} })
  expect((await import('../../src/renderer/src/composer-shortcuts')).enterMode.value).toBe('steer')
  expect((await import('../../src/renderer/src/themes')).activeTheme('dark').id).toBe('odin')
  expect(write).not.toHaveBeenCalled()
})
