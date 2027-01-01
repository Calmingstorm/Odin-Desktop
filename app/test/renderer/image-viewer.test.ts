// The picture viewer: zoom by key, button and click, and dragging a zoomed picture. Geometry comes from the test.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ImageViewer from '../../src/renderer/src/components/ImageViewer.vue'
import { flush, mount, type Host, type Mounted } from './component-host'
import { openPage, press } from './page'

type Box = Host & { scrollLeft: number; clientWidth: number; getBoundingClientRect: () => object }
type Picture = Host & { naturalWidth: number; naturalHeight: number; setPointerCapture: ReturnType<typeof vi.fn>; getBoundingClientRect: () => object }

let page: ReturnType<typeof openPage>
let view: Mounted
let stage: Box, image: Picture
const close = vi.fn()
const zoom = (): string => view.root.find('output')!.textContent()

beforeEach(() => {
  page = openPage()
  view = page.show(mount(ImageViewer, { src: 'blob:picture', name: 'Plan.png', onClose: close }))
  stage = view.root.querySelector('.image-stage') as Box
  image = view.root.find('img') as Picture
  // An 800 x 400 picture in a 400 x 300 window: 400 x 200 when it fits, in the middle.
  Object.assign(image, { naturalWidth: 800, naturalHeight: 400, setPointerCapture: vi.fn(), getBoundingClientRect: () => {
    const by = Number(zoom().replace('×', ''))
    return { left: -stage.scrollLeft, top: (by === 1 ? 50 : 0) - stage.scrollTop, width: 400 * by, height: 200 * by }
  } })
  Object.assign(stage, { scrollLeft: 0, clientWidth: 400, clientHeight: 300, scrollHeight: 2000, getBoundingClientRect: () => ({ left: 0, top: 0 }) })
})
afterEach(() => { view.unmount(); page.close(); vi.unstubAllGlobals(); close.mockClear() })

describe('the picture viewer', () => {
  it('zooms by key in steps and stops at both ends, leaving shortcuts with Ctrl alone', async () => {
    const dialog = view.root.find('dialog')!
    const hit = async (key: string, extra = {}) => { const event = press(key, stage, extra); dialog.fire('keydownStop' in dialog.props ? 'keydownStop' : 'keydown', event); await flush(); return event }
    expect(view.root.named('Zoom out').props.disabled).toBe(true)
    expect((await hit('+')).preventDefault).toHaveBeenCalledOnce()
    expect(zoom()).toBe('1.5×')
    await hit('=')
    expect(zoom()).toBe('2×')
    expect((await hit('+', { ctrlKey: true })).preventDefault).not.toHaveBeenCalled()
    expect((await hit('a')).preventDefault).not.toHaveBeenCalled()
    expect(zoom()).toBe('2×')
    await hit('-')
    expect(zoom()).toBe('1.5×')
    for (let i = 0; i < 9; i++) await hit('+')
    expect(zoom()).toBe('8×')
    expect(view.root.named('Zoom in').props.disabled).toBe(true)
    await hit('0')
    expect(zoom()).toBe('1×')
    expect(image.props.style).toBeUndefined()
  })

  it('keeps the clicked spot under the pointer and fits the picture again on the next click', async () => {
    const at = { clientX: 300, clientY: 150 } // three quarters along, in the middle
    image.fire('click', at); await flush()
    expect(zoom()).toBe('2×')
    expect(image.props.style).toMatchObject({ width: expect.stringContaining('* 2') })
    expect(stage.scrollLeft).toBe(300)
    expect(stage.scrollTop).toBe(50)
    image.fire('click', at); await flush()
    expect(zoom()).toBe('1×')
    view.root.named('Zoom in').click(); await flush()
    expect(zoom()).toBe('1.5×')
    view.root.button('Fit').click(); await flush()
    expect(zoom()).toBe('1×')
  })

  it('drags a zoomed picture by mouse without taking the drag for a click', async () => {
    const down = { pointerId: 1, pointerType: 'mouse', button: 0, clientX: 200, clientY: 100 }
    image.fire('pointerdown', down)
    image.fire('pointermove', { pointerId: 1, clientX: 100, clientY: 20 })
    expect(stage.scrollLeft).toBe(0) // it fits: nothing to drag
    image.fire('click', { clientX: 200, clientY: 150 }); await flush()
    const left = stage.scrollLeft, top = stage.scrollTop
    image.fire('pointerdown', { ...down, pointerType: 'touch' })
    image.fire('pointerdown', { ...down, button: 2 })
    expect(image.setPointerCapture).not.toHaveBeenCalled()
    image.fire('pointerdown', down)
    expect(image.setPointerCapture).toHaveBeenCalledExactlyOnceWith(1)
    image.fire('pointermove', { pointerId: 1, clientX: 198, clientY: 99 }) // a shaky click
    image.fire('pointermove', { pointerId: 2, clientX: 0, clientY: 0 })
    expect([stage.scrollLeft, stage.scrollTop]).toEqual([left, top])
    image.fire('pointermove', { pointerId: 1, clientX: 150, clientY: 70 })
    expect([stage.scrollLeft, stage.scrollTop]).toEqual([left + 50, top + 30])
    image.fire('lostpointercapture')
    image.fire('pointermove', { pointerId: 1, clientX: 0, clientY: 0 })
    expect(stage.scrollLeft).toBe(left + 50)
    image.fire('click', { clientX: 150, clientY: 70 }); await flush()
    expect(zoom()).toBe('2×') // the end of the drag did not zoom out
    image.fire('pointerdown', down)
    image.fire('lostpointercapture')
    image.fire('click', { clientX: 200, clientY: 100 }); await flush()
    expect(zoom()).toBe('1×')
  })

  it('closes from the button and from the space around the picture, not from the picture', async () => {
    image.fire('click', { clientX: 1, clientY: 1 }); await flush()
    expect(close).not.toHaveBeenCalled()
    view.root.named('Close image').click()
    const around = Object.keys(stage.props).find((name) => name.startsWith('onClick'))!
    ;(stage.props[around] as (event: unknown) => void)({ target: stage, currentTarget: stage })
    expect(close).toHaveBeenCalledTimes(2)
  })
})
