import { describe, expect, it, vi } from 'vitest'
import { registerIpc, type IpcDeps } from '../src/main/ipc'
import { loadViewPreferences } from '../src/main/view-preferences'
import { IPC } from '../src/shared/api'

const handlers = vi.hoisted(() => new Map<string, (event: unknown, raw: unknown) => Promise<unknown>>())
vi.mock('electron', () => ({ ipcMain: { handle: (channel: string, handler: (event: unknown, raw: unknown) => Promise<unknown>) => handlers.set(channel, handler) } }))
const frame = { url: 'app://odin/index.html', processId: 2, routingId: 3 }
const event = { sender: { id: 7 }, senderFrame: frame }
function fixture(admitting = true) {
  const setViewPreference = vi.fn()
  const request = vi.fn()
  registerIpc({ windowId: () => 7, mainFrame: () => frame, admitting: () => admitting,
    broker: { request }, setViewPreference } as unknown as IpcDeps)
  return { setViewPreference, request, save: handlers.get(IPC.setViewPreference)! }
}

describe('profile view preferences', () => {
  const preferences = { library: '{"pinned":["c1"]}', themes: '{"custom":[]}', revealUpdates: 'false', captions: '', enter: 'queue' }
  const tooLong = 'x'.repeat(5 * 1024 * 1024 + 1)

  it('projects only known strings, keeping valid siblings and ignoring unrelated app state', () => {
    expect(loadViewPreferences(undefined)).toEqual({})
    expect(loadViewPreferences({ ...preferences, path: '/private' })).toEqual(preferences)
    expect(loadViewPreferences({ library: tooLong, themes: 1, captions: '  one\ntwo  ', enter: 'future choice' }))
      .toEqual({ captions: '  one\ntwo  ', enter: 'future choice' })
  })

  it('passes each original string to the app, without using a core method', async () => {
    const { save, setViewPreference, request } = fixture()
    for (const [key, value] of Object.entries(preferences)) {
      expect(await save(event, { key, value })).toEqual({ ok: true, result: null })
    }
    expect(setViewPreference.mock.calls).toEqual(Object.entries(preferences))
    expect(request).not.toHaveBeenCalled()
  })

  it('rejects other keys, malformed values, path overrides and untrusted or late writes', async () => {
    const { save, setViewPreference } = fixture()
    const valid = { key: 'enter', value: 'queue' }
    for (const payload of [null, { ...valid, key: '__proto__' }, { ...valid, key: 'appearance' },
      { ...valid, path: '/elsewhere' }, { ...valid, value: true }, { ...valid, value: tooLong }]) {
      expect(await save(event, payload)).toMatchObject({ ok: false, error: { code: 'bad_request' } })
    }
    expect(await save({ ...event, senderFrame: { ...frame, routingId: 4 } }, valid))
      .toMatchObject({ ok: false, error: { code: 'unauthorized' } })
    expect(setViewPreference).not.toHaveBeenCalled()
    const closed = fixture(false)
    expect(await closed.save(event, valid)).toMatchObject({ ok: false, error: { code: 'busy' } })
    expect(closed.setViewPreference).not.toHaveBeenCalled()
  })
})
