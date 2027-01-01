import { describe, expect, it } from 'vitest'
import { HIGHLIGHT_MAX_CHARS, plainTextOf, renderHtml } from '../../src/renderer/src/markdown'
import { previewLine } from '../../src/shared/plain-text'

describe('rendering committed replies', () => {
  it('highlights code and gives every code block a copy button, fenced or indented', () => {
    const fenced = renderHtml('```python\ndef f():\n    return 1\n```')
    expect(fenced).toContain('<div class="code-block"><div class="code-bar">')
    expect(fenced).toContain('class="code-copy"')
    expect(fenced).toContain('hljs-keyword')
    expect(renderHtml('Run this:\n\n    make test\n')).toContain('class="code-copy"')
  })

  it('keeps code labels inert, the toolbar accessible and the original source intact', () => {
    const html = renderHtml('```ts filename="Message List.vue"\nconst x = 1\n```')
    expect(html).toContain('<b>Message List.vue</b><small>TypeScript</small>')
    expect(html).toContain('aria-label="Wrap lines" aria-pressed="true"')
    expect(html).toContain('aria-label="Line numbers" aria-pressed="false"')
    expect(html).toContain('aria-label="Expand code"')
    const evil = renderHtml('```html title="<img src=x onerror=alert()>"\n</code>\n```')
    expect(evil).not.toContain('<img')
    expect(evil).toContain('&lt;img')
    expect(renderHtml('```\n  a\n\n b\n```')).toContain('<pre><code>  a\n\n b\n</code></pre>')
  })

  it('recognizes quote labels and task markers without modifying escaped text or code', () => {
    for (const kind of ['note', 'tip', 'important', 'warning', 'caution']) {
      const html = renderHtml(`> [!${kind.toUpperCase()}]\n> An **example**.`)
      expect(html).toContain(`class="callout ${kind}"`)
      expect(html).toContain('<p>An <strong>example</strong>.</p>')
      expect(html).not.toContain('[!')
    }
    const list = renderHtml('- [x] **done**\n- [ ] still open\n- ordinary')
    expect(list).toContain('class="task done"')
    expect(list).toContain('class="task todo"')
    expect(list).toContain('<li>ordinary</li>')
    expect(renderHtml('> [!NOTE] not a marker\n\n> `[!TIP]`\n\n> \\[!WARNING]\n\n- \\[x] literal\n\n- `[ ]`')).not.toMatch(/class="(?:callout|task)/)
    expect(renderHtml('> [!TIP]\n>\n> Another paragraph.')).not.toContain('<p></p>')
    expect(renderHtml('> [!TIP]\n>\n> Another paragraph.')).toContain('<p>Another paragraph.</p>')
  })

  it('wraps tables for scrolling and copying without losing numeric alignment', () => {
    const html = renderHtml('| item | count |\n|---|---:|\n| rows | 2 |')
    expect(html).toContain('class="copy-table"')
    expect(html).toContain('<div class="table-scroll"><table>')
    expect(html).toContain('text-align:right')
    expect(html).toContain('</table></div></div>')
  })

  it('leaves very large code blocks unhighlighted', () => {
    const big = `\`\`\`python\n${'x = 1\n'.repeat(HIGHLIGHT_MAX_CHARS / 6 + 10)}\`\`\``
    const html = renderHtml(big)
    expect(html).toContain('<pre><code class="language-python">x = 1')
    expect(html).not.toContain('hljs-')
  })

  it('renders tables, and shows raw HTML as text rather than running it', () => {
    expect(renderHtml('| a | b |\n|---|---|\n| 1 | 2 |')).toContain('<table>')
    const html = renderHtml('<script>alert(1)</script> <img src=x onerror=alert(1)>')
    expect(html).not.toContain('<script>')
    expect(html).not.toContain('<img')
    expect(html).toContain('&lt;script&gt;')
  })

  it('opens links in the browser: every link gets a new-window target and no opener', () => {
    for (const text of ['[the docs](https://example.com/docs)', 'see https://example.com/plain']) {
      const html = renderHtml(text)
      expect(html).toMatch(/<a href="https:\/\/example\.com\/[a-z]+" target="_blank" rel="noopener noreferrer">/)
    }
  })

  it('renders Markdown images as links, so the window loads nothing remote', () => {
    const html = renderHtml('![a chart](https://example.com/chart.png)')
    expect(html).toContain('<a href="https://example.com/chart.png" target="_blank" rel="noopener noreferrer">a chart</a>')
    expect(html).not.toContain('<img')
  })
})

describe('copy as plain text', () => {
  it('drops Markdown syntax from text, code and tables', () => {
    const text = '# Title\n\nSome **bold** and [a link](https://example.com).\n\n```sh\nls -la\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |'
    expect(plainTextOf(text)).toBe('Title\n\nSome bold and a link.\n\nls -la\n\na\tb\n1\t2')
  })

  it('keeps the line breaks inside a paragraph', () => {
    expect(plainTextOf('First line\nsecond `line`  \nthird')).toBe('First line\nsecond line\nthird')
  })

  it('keeps list markers and nesting, one item per line', () => {
    const text = 'Steps:\n\n1. Pull\n2. Build\n   - fast\n   - clean\n3. Ship\n\n- one\n- two'
    expect(plainTextOf(text)).toBe('Steps:\n\n1. Pull\n2. Build\n  - fast\n  - clean\n3. Ship\n\n- one\n- two')
  })
})

describe('review round 1: code copy buttons work wherever Markdown is rendered', () => {
  it('copies the code of the block whose button was clicked', async () => {
    const copied: string[] = []
    ;(globalThis as unknown as { window: unknown }).window = {
      odin: { copyText: async (text: string) => (copied.push(text), { ok: true, result: { copied: true } }) }
    }
    const { onCodeCopyClick, tableText } = await import('../../src/renderer/src/code-copy')
    const status = { textContent: '', closest: () => null }
    const button = { className: 'code-copy', classList: { contains: () => false }, closest: () => ({
      querySelector: (selector: string) => selector === 'code' ? { textContent: 'make test\n' } : status
    }) }
    onCodeCopyClick({ target: { closest: () => button } as unknown as EventTarget })
    await new Promise((r) => setTimeout(r, 0))
    expect(copied).toEqual(['make test\n'])
    expect(status.textContent).toBe('Copied')
    const rows = [['A', 'B'], ['one', 'a\tb']].map(row => ({ cells: row.map(textContent => ({ textContent })) }))
    expect(tableText({ rows } as unknown as HTMLTableElement)).toBe('A\tB\none\ta b')
    onCodeCopyClick({ target: { closest: () => null } as unknown as EventTarget }) // a click elsewhere copies nothing
    expect(copied).toHaveLength(1)
  })
})

describe('one line for a list', () => {
  it('reads like the message, without marks or line breaks', () => {
    expect(previewLine('**Largest folders**\n\n1. `/usr/lib`: 9.1 GB\n2. `/usr/share`: 4.0 GB')).toBe('Largest folders 1. /usr/lib: 9.1 GB 2. /usr/share: 4.0 GB')
    expect(previewLine('## Result\n\nSee [the log](https://example.com/log).')).toBe('Result See the log.')
    expect(previewLine('snake_case and 2 * 3 stay')).toBe('snake_case and 2 * 3 stay')
    expect(previewLine('')).toBe('')
  })

  it('ends a long text with one sign and drops a mark that was cut in half', () => {
    const line = previewLine('word '.repeat(300))
    expect(line.length).toBeLessThanOrEqual(181)
    expect(line.endsWith('word…')).toBe(true)
    expect(previewLine('The **largest fold… [shortened]')).toBe('The largest fold…')
    expect(previewLine('**Result:** the file `/var/log/sys… [shortened]')).toBe('Result: the file /var/log/sys…')
    expect(previewLine('First `a` and **then `b` and more… [shortened]')).toBe('First a and then b and more…')
    expect(previewLine(`**${'word '.repeat(300)}**`)).toMatch(/^word word .*word…$/)
  })

  it('keeps stars and quotes that belong to the text, in code and outside of it', () => {
    for (const [text, line] of [
      ['Read `src/**/*.ts` and `**/*.py`', 'Read src/**/*.ts and **/*.py'],
      ['`2 ** 3` is 8, and 2 ** 3 too', '2 ** 3 is 8, and 2 ** 3 too'],
      ['Look in **/*.py for it… [shortened]', 'Look in **/*.py for it…'],
      ['The pattern `src/**/*.t… [shortened]', 'The pattern src/**/*.t…'],
      ['Call `f(**kwargs)… [shortened]', 'Call f(**kwargs)…'],
      ['**Result:** `2**3 + 4… [shortened]', 'Result: 2**3 + 4…'],
      ['**`a` is the largest fold… [shortened]', 'a is the largest fold…'],
      ['**`2**3 + 4… [shortened]', '2**3 + 4…'],
      ['**Files `**/*.py… [shortened]', 'Files **/*.py…'],
      ['All of it **… [shortened]', 'All of it…'],
      ['Cleared `dist/*`… [shortened]', 'Cleared dist/*…'],
      ['**Only `src/**/*`… [shortened]', 'Only src/**/*…'],
      ['**Sorted*… [shortened]', 'Sorted…'],
      ['**Only `src/**/*`*… [shortened]', 'Only src/**/*…'],
      ['That is 2 * … [shortened]', 'That is 2 *…'],
      ['The server is reachable.\n**Do not restart… [shortened]', 'The server is reachable. Do not restart…'],
      ['- Checked\n- **Files:** `src/**… [shortened]', '- Checked - Files: src/**…'],
      ['| File | Size |\n|---|---|\n| `src/**… [shortened]', 'File Size src/**…'],
      ['It passes *args on. **Done**… [shortened]', 'It passes *args on. Done…'],
      ['Ready (**✅ all*… [shortened]', 'Ready (✅ all…'],
      ['As *planned*… [shortened]', 'As planned…'],
      ['**✅ Done… [shortened]', '✅ Done…'],
      ['The Go handler expects *http.Request… [shortened]', 'The Go handler expects *http.Request…'],
      ['The wrapper forwards *args… [shortened]', 'The wrapper forwards *args…'],
      ['**It clears** dist/*… [shortened]', 'It clears dist/*…'],
      ['It calls run(**options… [shortened]', 'It calls run(**options…'],
      ['See [the report](https://example.com/a… [shortened]', 'See the report…'],
      ['Run **this:\n\n```sh\nls **/*.md… [shortened]', 'Run **this: ls **/*.md…'],
      ['A lone ` stays when nothing was cut', 'A lone ` stays when nothing was cut'],
      ['```sh\nls **/*.md\n```', 'ls **/*.md']
    ]) expect(previewLine(text!)).toBe(line)
  })
})
