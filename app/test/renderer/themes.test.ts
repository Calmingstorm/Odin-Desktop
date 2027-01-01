import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, flush } from './component-host'
import { activeTheme, applyTheme, collection, contrast, decodeThemes, deleteTheme, presets, readability, themeTokens } from '../../src/renderer/src/themes'

describe('device-local appearance', () => {
  let saved: string | null
  beforeEach(() => {
    saved = null
    collection.value = decodeThemes(null)
    vi.stubGlobal('window', { localStorage: { setItem: (_: string, value: string) => { saved = value } } })
  })
  afterEach(() => { collection.value = decodeThemes(null); vi.unstubAllGlobals() })

  it('provides paired palettes with readable labels and button text', () => {
    expect(presets.dark.map(t => t.id)).toEqual(presets.light.map(t => t.id))
    for (const t of [...presets.dark, ...presets.light]) {
      expect(readability(t)).toBe('')
      expect(contrast(themeTokens(t)['--on-accent']!, t.accent)).toBeGreaterThanOrEqual(4.5)
    }
  })
  it('separates reading defaults from UI typography and upgrades old themes in place', () => {
    expect(themeTokens(activeTheme('dark'))).toMatchObject({
      '--chat-size': '17px', '--chat-gap': '32px', '--chat-width': '820px', '--reply-weight': '450',
      '--reply-leading': '1.7', '--paragraph-gap': '16px', '--reply-font': expect.stringMatching(/^'Figtree'/)
    })
    const legacy = { ...activeTheme('dark'), id: 'custom-old', font: 'Mono', width: 750, size: 16,
      readingFont: undefined, leading: undefined, weight: undefined, paragraph: undefined }
    const restored = decodeThemes(JSON.stringify({ custom: [legacy], dark: legacy.id }))
    expect(restored.dark).toBe('custom-old')
    expect(restored.custom[0]).toMatchObject({ readingFont: 'Mono', width: 750, size: 16, weight: 450, leading: 170 })
    const updated = { ...restored.custom[0]!, size: 17.5, readingFont: 'Serif' as const }
    expect(applyTheme(updated)).toBe(true)
    expect(themeTokens(decodeThemes(saved).custom[0]!)['--reply-font']).toContain('Georgia')
    expect(themeTokens(updated)['--font-ui']).toContain('JetBrains')
  })
  it('previews edits in isolation and applies only a valid, named design', async () => {
    const Themes = (await import('../../src/renderer/src/views/settings/Themes.vue')).default
    const { state } = await import('../../src/renderer/src/store')
    const mode = state.dark ? 'dark' : 'light'
    const view = mount(Themes)
    try {
      const start = () => view.root.findAll(node => node.props.id === 'design-theme')[0]!.fire('click')
      const accent = () => view.root.findAll(node => node.props['aria-label'] === 'Accent hex')[0]!
      start(); await flush()
      accent().type('#123'); await flush()
      expect(view.root.button('Save & apply').props.disabled).toBe(true)
      view.root.button('Cancel').fire('click'); await flush()
      expect(saved).toBeNull()
      start(); await flush()
      const next = presets[mode][1]!.accent
      accent().type(next); await flush()
      expect(activeTheme(mode).id).toBe('odin')
      expect(view.root.button('Save & apply').props.disabled).toBe(false)
      view.root.button('Save & apply').fire('click'); await flush()
      expect(activeTheme(mode).accent).toBe(next)
      expect(decodeThemes(saved).custom).toHaveLength(1)
    } finally { view.unmount() }
  })

  it('stores separate choices, edits a copy and restores defaults on deletion', () => {
    const custom = { ...presets.dark[1]!, id: 'custom-night', name: 'Night', radius: 3 }
    expect(applyTheme(presets.light[2]!)).toBe(true)
    expect(applyTheme(custom)).toBe(true)
    collection.value = decodeThemes(saved)
    expect(activeTheme('light').id).toBe('grove')
    expect(activeTheme('dark').radius).toBe(3)
    expect(applyTheme({ ...custom, size: 19 })).toBe(true)
    expect(collection.value.custom).toHaveLength(1)
    expect(themeTokens(activeTheme('dark'))['--chat-size']).toBe('19px')
    expect(deleteTheme(custom)).toBe(true)
    expect(activeTheme('dark').id).toBe('odin')
    expect(activeTheme('light').id).toBe('grove')
  })
  it('rejects invalid colors, arbitrary CSS, inaccessible text and invalid geometry', () => {
    const custom = { ...presets.light[0]!, id: 'custom-test' }
    for (const bad of [{ font: 'toString' }, { size: 95 }, { accent: 'url(test)' }, { fg: custom.bg },
      { readingFont: '__proto__' }, { weight: 'url(x)' }, { leading: 0 }, { paragraph: -4 }, { size: 17.25 }]) {
      const restored = decodeThemes(JSON.stringify({ custom: [{ ...custom, ...bad }], light: custom.id }))
      expect(restored).toEqual(decodeThemes(null))
    }
    expect(decodeThemes('oops')).toEqual(decodeThemes(null))
  })
  it('leaves the selected theme unchanged when storage is denied', () => {
    vi.stubGlobal('window', { localStorage: { setItem: () => { throw Error('denied') } } })
    expect(applyTheme(presets.dark[1]!)).toBe(false)
    expect(activeTheme('dark').id).toBe('odin')
  })
})
