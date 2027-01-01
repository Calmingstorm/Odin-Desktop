import { afterEach, describe, expect, it, vi } from 'vitest'
import { h, ref } from 'vue'
import type { ArtifactRef, Message as ChatMessage } from '../../src/shared/api'
import Message from '../../src/renderer/src/components/Message.vue'
import appIcon from '../../resources/icon.svg'
import { flush, mount, type Mounted } from './component-host'

vi.mock('../../src/renderer/src/markdown', () => ({ renderMarkdown: (text: string) => `<p>${text}</p>` }))
vi.mock('../../src/renderer/src/artifacts', () => ({
  showsInline: (a: ArtifactRef) => a.kind === 'image' && a.available,
  images: { acquire: () => ({ url: Promise.resolve('blob:fixture'), release: vi.fn() }) }
}))
vi.mock('../../src/renderer/src/components/FileCard.vue', () => ({ default: { render: () => null } }))
vi.mock('../../src/renderer/src/components/ReportViewer.vue', () => ({ default: { render: () => null } }))

let mounted: Mounted | undefined
afterEach(() => { mounted?.unmount(); mounted = undefined })

const artifact = (kind: ArtifactRef['kind']): ArtifactRef => ({
  ref: 'tool-output', name: 'Generated output', mime: kind === 'image' ? 'image/png' : 'text/plain',
  size: 42, kind, available: true
})
const message = (patch: Partial<ChatMessage> = {}): ChatMessage => ({
  id: 'message', role: 'notice', text: 'Published output.', created_at: '2026-10-08T12:00:00Z', ...patch
})

describe('message authorship and app avatar', () => {
  it('offers both transcript actions without a separate side-message mode', () => {
    expect(Reflect.get(Message, 'props')).not.toHaveProperty('copyOnly')
    mounted = mount(Message, { message: message({ role: 'user' }), conversationId: 'chat', actions: true })
    expect(mounted.root.button('Thread from here')).toBeDefined()
    expect(mounted.root.button('Copy')).toBeDefined()
  })
  it('places uploaded photos before the caption, keeps voice indices and falls back on decode errors', async () => {
    const photo = { ref: 'a_' + '1'.repeat(32), name: 'photo.png', mime: 'image/png', size: 12 }
    const audio = { ref: 'voice', name: 'speech.webm', mime: 'audio/webm', size: 17, voice_note: true }
    mounted = mount(Message, { message: message({ role: 'user', attachments: [photo, audio] }), conversationId: 'chat',
      audio: [{ index: 1, filename: audio.name, status: 'sent' }] })
    await flush()
    const article = mounted.root.find('article')!
    const order = article.children.map(n => n.props.class)
    expect(order.indexOf('sent-images')).toBeLessThan(order.indexOf('body md'))
    expect(article.textContent()).toContain('heard')
    const photoButton = article.named('Expand photo.png')
    photoButton.fire('click'); await flush()
    expect(article.find('dialog')?.find('img')?.props.src).toBe('blob:fixture')
    article.named('Close image').fire('click'); await flush()
    expect(article.find('dialog')).toBeUndefined()
    photoButton.find('img')!.fire('error'); await flush()
    expect(article.textContent()).toContain('photo.png')
  })
  it('opens the existing assistant image, retaining its caption', async () => {
    mounted = mount(Message, { message: message({ role: 'assistant', artifacts: [artifact('image')] }), conversationId: 'chat' })
    await flush()
    mounted.root.named('Expand Generated output').fire('click'); await flush()
    expect(mounted.root.find('dialog')?.props['aria-label']).toBe('Generated output')
    expect(mounted.root.find('figcaption')?.textContent()).toBe('Generated output')
  })
  it('magnifies an image smaller than the window and restores fit', async () => {
    mounted = mount(Message, { message: message({ role: 'assistant', artifacts: [artifact('image')] }), conversationId: 'chat' })
    await flush()
    mounted.root.named('Expand Generated output').fire('click'); await flush()
    const dialog = mounted.root.find('dialog')!
    const img = dialog.find('img')!
    Object.assign(img, { naturalWidth: 160, naturalHeight: 90, getBoundingClientRect: () => ({ width: 160, height: 90, left: 320, top: 180 }) })
    Object.assign(img.parent!, { clientWidth: 800, clientHeight: 450, scrollLeft: 0, getBoundingClientRect: () => ({ left: 0, top: 0 }) })
    img.fire('click', { clientX: 400, clientY: 225 }); await flush()
    expect(dialog.find('output')!.textContent()).toBe('2×')
    expect(img.props.style).toMatchObject({ width: expect.stringMatching(/^calc\(min\(160px, 100cqw, .+cqh\) \* 2\)$/) })
    dialog.named('Zoom in').fire('click'); await flush()
    expect(dialog.find('output')!.textContent()).toBe('3×')
    dialog.named('Zoom out').fire('click'); await flush()
    expect(dialog.find('output')!.textContent()).toBe('2×')
    dialog.button('Fit').fire('click'); await flush()
    expect(dialog.find('output')!.textContent()).toBe('1×')
    expect(dialog.named('Zoom out').props.disabled).toBe(true)
  })

  it.each(['image', 'file'] as const)('presents a tool-delivered %s as Odin without changing transcript role', async (kind) => {
    const original = message({ author: 'odin', request_id: 'tool-request', artifacts: [artifact(kind)] })
    mounted = mount(Message, { message: original, conversationId: 'chat' })
    await flush()
    const article = mounted.root.find('article')!
    expect(article.props.class).toContain('assistant')
    expect(article.props['aria-label']).toMatch(/^Odin message at /)
    expect(mounted.root.textContent()).toContain('Odin')
    const avatar = mounted.root.findAll((n) => n.props.class === 'avatar')[0]!
    expect(avatar.find('img')!.props.src).toBe(appIcon)
    expect(original.role).toBe('notice')
  })

  it.each([
    message(),
    message({ request_id: 'task' }),
    message({ artifacts: [artifact('image')] }),
    message({ request_id: 'task', artifacts: [artifact('image')] }),
    message({ request_id: 'task', artifacts: [artifact('file')] }),
    message({ request_id: 'task', artifacts: [artifact('report')] })
  ])('keeps genuine system notices named Notice', async (notice) => {
    mounted = mount(Message, { message: notice, conversationId: 'chat' })
    await flush()
    expect(mounted.root.find('article')!.props.class).toContain('notice')
    expect(mounted.root.find('article')!.props['aria-label']).toMatch(/^Notice message at /)
    expect(mounted.root.findAll((n) => n.props.class === 'avatar')[0]!.find('img')).toBeUndefined()
  })

  it('uses the exact bundled SVG, sized and decorative, for a normal Odin reply', async () => {
    mounted = mount(Message, { message: message({ role: 'assistant' }), conversationId: 'chat' })
    await flush()
    const avatar = mounted.root.findAll((n) => n.props.class === 'avatar')[0]!
    const logo = avatar.find('img')!
    expect(avatar.props['aria-hidden']).toBe('true')
    expect(logo.props.src).toBe(appIcon)
    expect(logo.props.alt).toBe('')
    expect(logo.props.width).toBe('36')
    expect(logo.props.height).toBe('36')
  })

  it('does not attribute user attachments to Odin', async () => {
    mounted = mount(Message, { message: message({ role: 'user', request_id: 'task', artifacts: [artifact('file')] }), conversationId: 'chat' })
    await flush()
    expect(mounted.root.find('article')!.props['aria-label']).toMatch(/^You message at /)
    expect(mounted.root.findAll((n) => n.props.class === 'avatar')[0]!.find('img')).toBeUndefined()
  })
  it('lets go of a picture that left the message and of the rest with it', async () => {
    const released: string[] = []
    const { images } = await import('../../src/renderer/src/artifacts')
    const acquire = vi.spyOn(images, 'acquire').mockImplementation((a) => ({ url: Promise.resolve(`blob:${a.ref}`), release: () => { released.push(a.ref) } }))
    const picture = (ref: string) => ({ ...artifact('image'), ref, name: ref })
    const current = ref(message({ role: 'assistant', artifacts: [picture('one'), picture('two')] }))
    mounted = mount({ render: () => h(Message, { message: current.value, conversationId: 'chat' }) })
    await flush()
    mounted.root.named('Expand one').fire('click'); await flush()
    expect(mounted.root.find('dialog')).toBeDefined()
    current.value = message({ role: 'assistant', artifacts: [picture('two'), picture('three')] }); await flush()
    expect(released).toEqual(['one'])
    expect(mounted.root.find('dialog')).toBeUndefined() // the enlarged one is gone
    expect(mounted.root.findAll((n) => n.tag === 'img' && String(n.props.src).startsWith('blob:')).map((n) => n.props.src)).toEqual(['blob:two', 'blob:three'])
    expect(acquire).toHaveBeenCalledTimes(3)
    mounted.unmount(); mounted = undefined
    expect(released).toEqual(['one', 'two', 'three'])
    acquire.mockRestore()
  })
})
