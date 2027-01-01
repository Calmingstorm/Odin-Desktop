// Folders in the chat list: made, renamed, colored, ungrouped and filled by dragging or from a chat's menu.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Conversation } from '../../src/shared/api'
import { flush, Host, mount, type Mounted } from './component-host'
import { openPage } from './page'

// Teleport's placement is a browser boundary; keep its children on the object renderer.
vi.mock('vue', async (original) => {
  const actual = await original<typeof import('vue')>()
  const teleport = actual.Teleport as unknown as { process: (...args: unknown[]) => void }
  return { ...actual, Teleport: { ...teleport, process(...args: unknown[]) {
    const node = args[1] as { props: Record<string, unknown> }
    node.props = { ...node.props, to: args[2], disabled: true }
    return teleport.process(...args)
  } } }
})

const chat = (id: string, minutes: number, extra: Partial<Conversation> = {}): Conversation => ({ id, title: `Chat ${id}`, rev: 1, parent_id: null,
  unread: 0, archived: false, updated_at: new Date(Date.UTC(2027, 0, 1, 12) - minutes * 60_000).toISOString(), ...extra })
let page: ReturnType<typeof openPage>
let view: Mounted
let library: typeof import('../../src/renderer/src/library')['library']
let dialog: typeof import('../../src/renderer/src/dialog')['dialog']
let state: typeof import('../../src/renderer/src/store')['state']
const save = vi.fn(async (_key: string, _value: string) => ({ ok: true }))
const list = () => view.root.find('nav')!
const section = (label: string): Host => list().findAll((node) => node.tag === 'section' && node.textContent().includes(label))[0]!
const chats = (label: string): string[] => section(label).querySelectorAll('.conv-title').map((node) => node.textContent())
const row = (id: string): Host => list().querySelectorAll('.conv-row').find((node) => node.textContent().includes(`Chat ${id}`))!
const drop = (target: Host, type = 'drop') => { const name = Object.keys(target.props).find((one) => one.toLowerCase() === `on${type}`)!; (target.props[name] as (event: unknown) => void)({ preventDefault: vi.fn() }) }

beforeEach(async () => {
  vi.resetModules()
  page = openPage()
  Object.defineProperty(Host.prototype, 'getBoundingClientRect', { configurable: true, value: () => ({ bottom: 40, right: 240 }) })
  vi.stubGlobal('window', { odin: { setViewPreference: save }, innerHeight: 600, innerWidth: 800 })
  ;({ library } = await import('../../src/renderer/src/library'))
  ;({ dialog } = await import('../../src/renderer/src/dialog'))
  ;({ state } = await import('../../src/renderer/src/store'))
  state.conversations = [chat('a', 1), chat('b', 2), chat('c', 3)]
  view = page.show(mount((await import('../../src/renderer/src/components/ConversationList.vue')).default))
  await flush()
})
afterEach(() => { view.unmount(); page.close(); Reflect.deleteProperty(Host.prototype, 'getBoundingClientRect'); vi.unstubAllGlobals(); save.mockClear() })

async function newFolder(name: string): Promise<void> {
  list().named('New folder').click(); await flush()
  expect(dialog.current).toMatchObject({ title: 'New folder', confirmLabel: 'Create', input: { value: '', label: 'Folder name', maxLength: 60 } })
  dialog.current!.resolve(name); await flush()
}

describe('folders', () => {
  it('makes one from a name, and none when the name is empty or the question is cancelled', async () => {
    await newFolder('Servers')
    await newFolder('   ')
    list().named('New folder').click(); await flush()
    dialog.current!.resolve(null); await flush()
    await newFolder('Home')
    expect(library.folders.map((folder) => [folder.name, folder.expanded])).toEqual([['Servers', true], ['Home', true]])
    expect(library.folders[0]!.tint).not.toBe(library.folders[1]!.tint)
    expect(save).toHaveBeenLastCalledWith('library', expect.stringContaining('"Home"'))
  })

  it('renames, colors and ungroups without touching a chat', async () => {
    await newFolder('Servers')
    const edit = () => list().named('Edit Servers folder')
    library.membership = { a: library.folders[0]!.id }; await flush()
    edit().click(); await flush()
    expect(edit().props['aria-expanded']).toBe(true)
    const colors = list().findAll((node) => String(node.props['aria-label']).startsWith('Color: '))
    const other = colors.find((node) => node.props['aria-pressed'] === false)!
    other.click(); await flush()
    expect(`Color: ${library.folders[0]!.tint}`).toBe(other.props['aria-label'])
    list().button('Rename').click(); await flush()
    expect(dialog.current).toMatchObject({ title: 'Rename folder', confirmLabel: 'Rename', input: { value: 'Servers' } })
    dialog.current!.resolve('Machines'); await flush()
    expect(library.folders).toMatchObject([{ name: 'Machines' }])
    expect(chats('Machines')).toEqual(['Chat a'])
    list().named('Edit Machines folder').click(); await flush()
    list().button('Ungroup').click(); await flush()
    expect(library.folders).toEqual([])
    expect(library.membership).toEqual({})
    expect(chats('Recent')).toEqual(['Chat a', 'Chat b', 'Chat c'])
  })

  it('moves a dragged chat into a folder and back, and ignores a drop that belongs nowhere', async () => {
    await newFolder('Servers')
    const id = library.folders[0]!.id
    row('b').fire('dragstart')
    drop(section('Servers'), 'dragover'); await flush()
    expect(String(section('Servers').props.class)).toContain('drop-target')
    drop(section('Servers')); await flush()
    expect(library.membership).toEqual({ b: id })
    expect(String(section('Servers').props.class)).not.toContain('drop-target')
    expect(chats('Servers')).toEqual(['Chat b'])
    row('b').fire('dragstart')
    drop(section('Folders')); await flush() // the heading is no folder
    row('b').fire('dragstart'); row('b').fire('dragend'); drop(section('Recent')); await flush() // let go elsewhere first
    expect(library.membership).toEqual({ b: id })
    row('b').fire('dragstart'); drop(section('Recent')); await flush()
    expect(library.membership).toEqual({})
  })

  it('pins and moves a chat from its menu', async () => {
    await newFolder('Servers')
    const menu = async (text: string) => {
      const opener = list().named('Actions for Chat a')
      opener.fire(Object.keys(opener.props).find((name) => name === 'onClick') ? 'click' : 'clickStop', { currentTarget: opener, stopPropagation: vi.fn() }); await flush()
      const item = view.root.findAll((node) => node.props.role === 'menuitem' && node.textContent() === text)
      expect(item).toHaveLength(1)
      item[0]!.click(); await flush()
      expect(view.root.findAll((node) => node.props.role === 'menu')).toHaveLength(0)
    }
    await menu('Pin chat')
    expect(chats('Pinned')).toEqual(['Chat a'])
    await menu('Unpin')
    expect(library.pins).toEqual([])
    await menu('Move to Servers')
    expect(library.membership).toEqual({ a: library.folders[0]!.id })
    await menu('Move to Recent')
    expect(library.membership).toEqual({})
    expect(state.conversations).toHaveLength(3)
  })
})
