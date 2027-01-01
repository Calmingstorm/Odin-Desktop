// Odin 4.35.0 carry: Settings -> General's live-updates row (the same `live_updates` setting as the chat
// header's switch), with the settings store mocked as in ui-v1-timezone.test.ts.
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { flush, mount, type Host, type Mounted } from './component-host'

let mounted: Mounted | undefined
const saves = vi.fn()
const meta = { schema_version: 1, revision: 'revision', status: { counts: {}, desired_revision: 'revision', effective_revision: 'revision' }, fields: [] as any[] }
const settings = { meta, metaEpoch: 0, metaCoreInstanceId: 'core-1', fields: {} as Record<string, any>, error: '', unavailable: false }

function liveUpdates(extra: Record<string, unknown> = {}) {
  return { path: 'live_updates', label: 'Live updates', description: '', type: 'boolean', enum: null, constraints: {},
    desired: false, effective: false, sensitivity: 'public', apply_handler: null, apply_state: 'applied',
    pending_restart: false, ...extra }
}

beforeEach(async () => {
  vi.resetModules()
  saves.mockReset()
  meta.fields = [liveUpdates()]
  settings.fields = {}
  const { reactive } = await import('vue')
  vi.doMock('../../src/renderer/src/stores/settings', () => ({ settings: reactive(settings), saveField: saves, resetField: vi.fn() }))
  ;(globalThis as any).window = { odin: { getDesktopInfo: async () => ({ ok: false, error: { message: 'Unavailable' } }) } }
  const { state } = await import('../../src/renderer/src/store')
  state.app = { ...state.app, link: 'ready', coreInstanceId: 'core-1' }
})
afterEach(() => { mounted?.unmount(); mounted = undefined; vi.doUnmock('../../src/renderer/src/stores/settings') })

async function general(): Promise<Host> {
  mounted = mount((await import('../../src/renderer/src/views/settings/General.vue')).default)
  await flush()
  return mounted.root
}

// The canonical curated id, which the real-core smoke maps back to the schema path.
const CONTROL = 'settings-curated-live_updates'
const switchIn = (root: Host) => root.findAll((node) => node.props.id === CONTROL)[0]!

it('shows the saved value in a Conversations row and saves a change through saveField', async () => {
  saves.mockResolvedValue(true)
  const root = await general()
  expect(root.textContent()).toContain('Conversations')
  const input = switchIn(root)
  expect(input.props).toMatchObject({ role: 'switch', 'aria-label': 'Live updates', checked: false, disabled: false })
  const explanation = root.findAll((node) => node.props.id === input.props['aria-describedby'])
  expect(explanation.map((node) => node.textContent())).toEqual([expect.stringMatching(/post short progress notes while working/i)])
  input.fire('change', { target: { checked: true } })
  await flush()
  expect(saves).toHaveBeenCalledTimes(1)
  expect(saves.mock.calls[0]![0]).toMatchObject({ path: 'live_updates' })
  expect(saves.mock.calls[0]![1]).toBe(true)
})

it('goes back to the saved value when a save is refused, and shows the store message', async () => {
  saves.mockImplementation(async (field: { path: string }) => {
    // Through the reactive store the component reads, as the real saveField does.
    const store = await import('../../src/renderer/src/stores/settings')
    store.settings.fields[field.path] = { status: 'error', message: 'Disk is read-only' }
    return false
  })
  const root = await general()
  const before = switchIn(root)
  before.fire('change', { target: { checked: true } })
  for (let turn = 0; turn < 3; turn += 1) await flush()  // the save settles, then the switch remounts
  const after = switchIn(root)
  expect(after).not.toBe(before)
  expect(after.props.checked).toBe(false)
  expect(after.props['aria-invalid']).toBe(true)
  expect(root.textContent()).toContain('Disk is read-only')
})

it('is read-only when another control owns the setting and never saves from here', async () => {
  meta.fields = [liveUpdates({ apply_handler: 'section.owned' })]
  const root = await general()
  const before = switchIn(root)
  expect(before.props.disabled).toBe(true)
  before.fire('change', { target: { checked: true } })
  await flush()
  expect(saves).not.toHaveBeenCalled()
  expect(switchIn(root)).not.toBe(before)
})

it('has no row until the setting exists', async () => {
  meta.fields = []
  const root = await general()
  expect(root.findAll((node) => node.props.id === CONTROL)).toEqual([])
})
