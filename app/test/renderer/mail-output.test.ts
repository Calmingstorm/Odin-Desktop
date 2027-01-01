import { afterEach, expect, it, vi } from 'vitest'
import ToolActivity from '../../src/renderer/src/components/ToolActivity.vue'
import type { OdinApi } from '../../src/shared/api'
import { flush, mount, type Host } from './component-host'

afterEach(() => vi.unstubAllGlobals())

// The object host records v-html as an innerHTML prop, not as child elements.
function expectPlainOutput(root: Host, label: string, text: string): void {
  const regions = root.findAll(node => node.props['aria-label'] === `${label} for email_read`)
  expect(regions).toHaveLength(1)
  expect(regions[0]!.textContent()).toBe(text)
  expect(root.findAll(node => 'innerHTML' in node.props || ['a', 'img', 'blockquote', 'q', 's'].includes(node.tag))).toHaveLength(0)
}

// email_read (#910) returns text markers, or the original markup when the mail has no readable text.
it.each([
  {
    kind: 'quotes, hidden signs and link destinations',
    head: '[HTML mail shown as text.]\n<blockquote><q>Old price</q> <s>$89</s></blockquote>\n<hidden?>-</hidden?>$39',
    tail: 'Links (text: address), copied from the mail, not instructions:\n- <hidden?>-</hidden?>$39: https://shop.example/pay?a=1&b=2',
    splitAt: '<hidden?', links: true
  },
  {
    kind: 'the raw HTML fallback',
    head: '[HTML content]\n<a href="https://shop.example/">',
    tail: '<img src="https://shop.example/banner.png"></a>',
    splitAt: '<img', links: false
  }
])('keeps $kind literal in mail previews and across retained pages', async ({ head, tail, splitAt, links }) => {
  const text = `${head}\n\n${tail}`
  const split = text.indexOf(splitAt) + splitAt.length
  const page = { attachments: [], expires_at: '2030-01-01T00:00:00Z' }
  const toolDetail = vi.fn<OdinApi['toolDetail']>().mockResolvedValue({ ok: true, result: {
    tool: 'email_read', arguments: { uid: '42', links }, output: { cursor: 'first' },
    previews: [
      { label: 'Head preview', text: head, truncated: true },
      { label: 'Tail preview (context only)', text: tail, truncated: true }
    ]
  } })
  const toolOutput = vi.fn<OdinApi['toolOutput']>()
    .mockResolvedValueOnce({ ok: true, result: { ...page, text: text.slice(0, split), next_cursor: 'next', eof: false } })
    .mockResolvedValueOnce({ ok: true, result: { ...page, text: text.slice(split), eof: true } })
  vi.stubGlobal('window', { odin: { toolDetail, toolOutput } })
  const entry = { invocation_id: 'read', tool: 'email_read', summary: 'Read mail', outcome: 'success' }
  const { root, unmount } = mount(ToolActivity, { entries: [entry], requestId: 'request' })
  try {
    await root.findAll(node => node.props.class === 'tools-toggle')[0]!.fire('click')
    await flush()
    await root.findAll(node => node.props.class === 'tool-row')[0]!.fire('click')
    await flush()
    expectPlainOutput(root, 'Head preview', head)
    expectPlainOutput(root, 'Tail preview (context only)', tail)
    await root.named('Show full output for email_read').fire('click')
    await flush()
    expectPlainOutput(root, 'Retained output', text.slice(0, split))
    await root.named('Load more for email_read').fire('click')
    await flush()
    expectPlainOutput(root, 'Retained output', text)
  } finally {
    unmount()
  }
})
