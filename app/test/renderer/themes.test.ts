import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, flush } from './component-host'
import { activeTheme, applyTheme, collection, contrast, decodeThemes, deleteTheme, presets, readability, readingTokens, themeTokens } from '../../src/renderer/src/themes'

describe('profile appearance', () => {
  let saved: string | null
  beforeEach(() => {
    saved = null
    collection.value = decodeThemes(null)
    vi.stubGlobal('window', { odin: { setViewPreference: async (key: string, value: string) => {
      if (key === 'themes') saved = value
      return { ok: true }
    } } })
  })
  afterEach(() => { collection.value = decodeThemes(null); vi.unstubAllGlobals() })

  it('provides paired palettes with readable labels and button text', () => {
    expect(presets.dark.map(t => t.id)).toEqual(presets.light.map(t => t.id))
    for (const t of [...presets.dark, ...presets.light]) {
      expect(readability(t)).toBe('')
      for (const surface of [t.bg, t.side, t.panel]) expect(contrast(t.muted, surface)).toBeGreaterThanOrEqual(4.5)
      expect(contrast(themeTokens(t)['--on-accent']!, t.accent)).toBeGreaterThanOrEqual(4.5)
    }
  })
  it('uses Figtree at startup and the platform font only when System is chosen', () => {
    for (const mode of ['dark', 'light'] as const) {
      const theme = activeTheme(mode)
      expect(readingTokens(theme)['--font-ui']).toMatch(/^'Figtree'/)
      const system = themeTokens({ ...theme, font: 'System', readingFont: 'System' })
      expect(system['--font-ui']).toMatch(/^system-ui,/)
      expect(system['--reply-font']).toMatch(/^system-ui,/)
    }
  })
  it('keeps a previously saved 3:1 palette selectable, but requires 4.5:1 when designing', async () => {
    const legacy = { ...presets.light[0]!, id: 'custom-past', name: 'Past', muted: '#838383' }
    expect(contrast(legacy.muted, legacy.side)).toBeGreaterThan(3)
    expect(readability(legacy)).toContain('Secondary text and Canvas to at least 4.5:1')
    expect(await applyTheme(legacy)).toBe(false)
    collection.value = decodeThemes(JSON.stringify({ light: legacy.id, custom: [legacy] }))
    expect(activeTheme('light').id).toBe(legacy.id)
    await applyTheme(presets.light[1]!)
    expect(await applyTheme(collection.value.custom[0]!)).toBe(true)
    expect(decodeThemes(saved)).toMatchObject({ light: legacy.id, custom: [legacy] })
    expect(decodeThemes(JSON.stringify({ custom: [{ ...legacy, muted: '#eeeeee' }] })).custom).toEqual([])
  })
  it('separates reading defaults from UI typography and upgrades old themes in place', async () => {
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
    expect(await applyTheme(updated)).toBe(true)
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
      const copy = view.root.named('Copy Odin copy')
      expect(copy.textContent()).toBe('Copy')
      copy.fire('click'); await flush()
      view.root.findAll(node => node.props['aria-label'] === 'Secondary text hex')[0]!.type('#838383')
      await flush()
      expect(view.root.textContent()).toContain('4.5:1')
      expect(view.root.button('Save & apply').props.disabled).toBe(true)
      view.root.button('Cancel').fire('click'); await flush()
      view.root.named('Delete Odin copy').fire('click'); await flush()
      view.root.button('Confirm delete').fire('click'); await flush()
      expect(view.root.textContent()).toContain('Odin copy deleted.')
      expect(activeTheme(mode).id).toBe('odin')
    } finally { view.unmount() }
  })

  it('keeps newer edits open while a design is being saved', async () => {
    const Themes = (await import('../../src/renderer/src/views/settings/Themes.vue')).default
    let finish!: (reply: { ok: boolean }) => void
    vi.stubGlobal('window', { odin: { setViewPreference: () => new Promise(resolve => { finish = resolve }) } })
    const view = mount(Themes)
    try {
      view.root.findAll(node => node.props.id === 'design-theme')[0]!.fire('click'); await flush()
      view.root.button('Save & apply').fire('click'); await flush()
      const name = view.root.find('input')!
      name.type('Next edit')
      finish({ ok: true }); await flush()
      expect(view.root.find('input')?.value).toBe('Next edit')
      expect(view.root.button('Save & apply').props.disabled).toBe(false)
      expect(view.root.textContent()).not.toContain('saved for')
    } finally { view.unmount() }
  })
  it('stores separate choices, edits a copy and restores defaults on deletion', async () => {
    const custom = { ...presets.dark[1]!, id: 'custom-night', name: 'Night', radius: 3 }
    expect(await applyTheme(presets.light[2]!)).toBe(true)
    expect(await applyTheme(custom)).toBe(true)
    collection.value = decodeThemes(saved)
    expect(activeTheme('light').id).toBe('grove')
    expect(activeTheme('dark').radius).toBe(3)
    expect(await applyTheme({ ...custom, size: 19 })).toBe(true)
    expect(collection.value.custom).toHaveLength(1)
    expect(themeTokens(activeTheme('dark'))['--chat-size']).toBe('19px')
    expect(await deleteTheme(custom)).toBe(true)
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
  it('shows the last confirmed palette when the next profile save fails', async () => {
    const Themes = (await import('../../src/renderer/src/views/settings/Themes.vue')).default
    const { state } = await import('../../src/renderer/src/store')
    const mode = state.dark ? 'dark' : 'light'
    await applyTheme(presets[mode][0]!)
    vi.stubGlobal('window', { odin: { setViewPreference: vi.fn().mockResolvedValueOnce({ ok: true }).mockRejectedValueOnce(Error('denied')) } })
    const view = mount(Themes)
    try {
      view.root.button('Fjord').fire('click')
      view.root.button('Grove').fire('click'); await flush()
      expect(activeTheme(mode).id).toBe('fjord')
      expect(view.root.textContent()).toContain('Could not save your themes to your profile.')
      expect(view.root.textContent()).not.toContain('saved for')
    } finally { view.unmount() }
  })
})
