// The panels under the top bar: where they open and when they close by themselves.
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { h } from 'vue'
import HeaderPopover from '../../src/renderer/src/components/HeaderPopover.vue'
import { flush, Host, mount, type Mounted } from './component-host'
import { openPage } from './page'

let page: ReturnType<typeof openPage>
let view: Mounted
let resize: Record<string, () => void>
const hidePopover = vi.fn()
const window = { innerWidth: 1200, innerHeight: 700, odin: {}, addEventListener: (type: string, fn: () => void) => { resize[type] = fn }, removeEventListener: (type: string) => { delete resize[type] } }

beforeEach(() => {
  page = openPage()
  resize = {}
  window.innerWidth = 1200; window.innerHeight = 700
  vi.stubGlobal('window', window)
  view = page.show(mount({ render: () => h(HeaderPopover, { id: 'usage', heading: 'Usage', closeLabel: 'Close usage', 'aria-label': 'Usage' }, { default: () => h('p', 'Limits') }) }))
  Object.assign(trigger(), { getBoundingClientRect: () => ({ bottom: 50, right: window.innerWidth - 150 }) })
  Object.assign(panel(), { hidePopover })
})
afterEach(() => { view.unmount(); page.close(); vi.unstubAllGlobals(); hidePopover.mockClear() })
const trigger = (): Host => view.root.named('Usage')
const panel = (): Host => view.root.querySelector('#usage')!
const turn = (newState: string) => { panel().fire('beforetoggle', { newState }); return flush() }

it('opens below its button, stays inside the window and follows a resize only while open', async () => {
  await turn('open')
  expect(panel().style).toMatchObject({ top: '59px', right: '150px', maxHeight: '629px' })
  window.innerWidth = 400; window.innerHeight = 120; resize.resize!()
  expect(panel().style).toMatchObject({ right: '62px', maxHeight: '80px' })
  await turn('closed')
  expect(resize).toEqual({})
  expect(trigger().props['aria-expanded']).toBe(false)
  await turn('open'); view.unmount()
  expect(resize).toEqual({})
  view = page.show(mount({ render: () => null }))
})

it('closes when focus moves on to another part of the window, and gives focus back on its own button', async () => {
  const outside = new Host('button'); outside.parent = page.body; page.body.children.push(outside)
  panel().fire('focusout', { relatedTarget: outside })
  expect(hidePopover).not.toHaveBeenCalled() // it is not open
  await turn('open')
  for (const next of [null, trigger(), panel().find('p')!]) { trigger().fire('focusout', { relatedTarget: next }); panel().fire('focusout', { relatedTarget: next }) }
  expect(hidePopover).not.toHaveBeenCalled()
  panel().fire('focusout', { relatedTarget: outside })
  expect(hidePopover).toHaveBeenCalledOnce()
  view.root.named('Close usage').click()
  expect(hidePopover).toHaveBeenCalledTimes(2)
  expect(page.page.activeElement).toBe(trigger())
})
