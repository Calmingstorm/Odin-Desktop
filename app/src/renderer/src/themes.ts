import { ref } from 'vue'
import { viewPreference } from './view-preferences'

export type Mode = 'light' | 'dark'
export const colorFields = {
  bg: 'Canvas', side: 'Sidebar', panel: 'Composer & menus', raise: 'Raised surfaces', bubble: 'Your messages',
  fg: 'Text', muted: 'Secondary text', accent: 'Accent', ok: 'Success', warn: 'Warning', bad: 'Error',
  code: 'Code blocks', 'hl-keyword': 'Keywords', 'hl-string': 'Strings', 'hl-title': 'Functions',
  'hl-constant': 'Numbers', 'hl-comment': 'Comments'
} as const
export type ColorKey = keyof typeof colorFields
export const colorKeys = Object.keys(colorFields) as ColorKey[]
export const fonts = {
  System: 'system-ui, sans-serif',
  Figtree: "'Figtree', system-ui, sans-serif",
  Bricolage: "'Bricolage Grotesque', system-ui, sans-serif",
  Mono: "'JetBrains Mono', monospace"
} as const
export const readingFonts = { ...fonts, Serif: "'Sitka Text', 'Sitka', Georgia, serif" } as const
export const sliders = {
  size: { label: 'Message size', min: 14, max: 22, step: 0.5, unit: 'px' },
  weight: { label: 'Reply weight', min: 350, max: 600, step: 25, unit: '' },
  leading: { label: 'Line height', min: 135, max: 200, step: 5, unit: '%' },
  paragraph: { label: 'Paragraph gap', min: 6, max: 28, step: 2, unit: 'px' },
  width: { label: 'Reading width', min: 540, max: 980, step: 10, unit: 'px' },
  radius: { label: 'Corners', min: 0, max: 15, unit: 'px' },
  spacing: { label: 'Message spacing', min: 12, max: 40, unit: 'px' },
  edge: { label: 'Border strength', min: 4, max: 28, unit: '%' }
} as const
export type Dimension = keyof typeof sliders
export function sliderStep(key: Dimension): number {
  const range = sliders[key]
  return 'step' in range ? range.step : 1
}
export type Theme = Record<ColorKey, string> & Record<Dimension, number> & {
  id: string; name: string; mode: Mode; font: keyof typeof fonts; readingFont: keyof typeof readingFonts
}
const reading = { readingFont: 'Figtree' as const, weight: 450, leading: 170, paragraph: 16 }
const defaults = { ...reading, id: 'odin', name: 'Odin', font: 'Figtree' as const, size: 17, radius: 9, spacing: 32, width: 820, edge: 9 }
const dark: Theme = {
  ...defaults, mode: 'dark', bg: '#202123', side: '#191a1c', panel: '#2b2c2f', raise: '#38393d', bubble: '#313235',
  fg: '#f2f1ef', muted: '#acadb4', accent: '#bbbcf5', ok: '#98c6b5', warn: '#e4bb83', bad: '#f1a7aa', code: '#191a1c',
  'hl-keyword': '#ff7b72', 'hl-string': '#a5d6ff', 'hl-title': '#d2a8ff', 'hl-constant': '#79c0ff', 'hl-comment': '#8b949e'
}
const light: Theme = {
  ...defaults, mode: 'light', bg: '#fcfcfa', side: '#f3f3f0', panel: '#ffffff', raise: '#e9e9e6', bubble: '#efefeb',
  fg: '#222326', muted: '#5c5e65', accent: '#5655a3', ok: '#326a56', warn: '#8a5a0e', bad: '#b42318', code: '#efefeb',
  'hl-keyword': '#b31d28', 'hl-string': '#032f62', 'hl-title': '#6f42c1', 'hl-constant': '#005cc5', 'hl-comment': '#57606a'
}
// Original Raven colours and typography, without restoring the extra navigation rail.
const raven = { id: 'legacy-raven', name: 'Raven Regrets', font: 'Figtree' as const, size: 15, width: 900, spacing: 18, radius: 5, edge: 13 }
export const presets: Record<Mode, Theme[]> = {
  dark: [dark,
    { ...dark, id: 'fjord', name: 'Fjord', bg: '#141e2c', side: '#0e1621', panel: '#1e2b3c', raise: '#2b3d51', bubble: '#253b53', accent: '#8dd8ff', fg: '#edf6ff', muted: '#a4b9ce', code: '#0e1723' },
    { ...dark, id: 'grove', name: 'Grove', bg: '#172320', side: '#111b18', panel: '#22312d', raise: '#34433e', bubble: '#2a4038', accent: '#a4e7b5', fg: '#edf6e9', muted: '#a7bfb4', code: '#101b16' },
    { ...dark, id: 'ember', name: 'Ember', bg: '#241f1d', side: '#1d1816', panel: '#342b27', raise: '#44372f', bubble: '#443028', accent: '#ffb483', fg: '#fff2e5', muted: '#ccb5a5', code: '#191412' },
    { ...dark, id: 'iris', name: 'Iris', bg: '#201b2b', side: '#181322', panel: '#2e263c', raise: '#3e334d', bubble: '#402f52', accent: '#dcadff', fg: '#f9f1ff', muted: '#c4b1d5', code: '#191422' },
    { ...dark, ...raven, bg: '#0e1115', side: '#0b0e11', panel: '#151a20', raise: '#1d232b', bubble: '#12302c', accent: '#6fd0c3', fg: '#e6ebf1', muted: '#aab5c1', code: '#0a0d10', ok: '#5cc48a', bad: '#f28b82', warn: '#e8b04b' }
  ],
  light: [light,
    { ...light, id: 'fjord', name: 'Fjord', bg: '#f5f9fe', side: '#e6eff9', panel: '#ffffff', raise: '#dce8f4', bubble: '#dcecff', accent: '#125d9b', fg: '#172d44', muted: '#485f76', code: '#e8f0fb' },
    { ...light, id: 'grove', name: 'Grove', bg: '#f6faf4', side: '#e6efe5', panel: '#ffffff', raise: '#dce8db', bubble: '#d8eddf', accent: '#226447', fg: '#1d3529', muted: '#506555', code: '#e7f1e7' },
    { ...light, id: 'ember', name: 'Ember', bg: '#fdf8f0', side: '#f3eade', panel: '#fffdf8', raise: '#ebdfd3', bubble: '#f7e4d7', accent: '#9a411b', fg: '#38271e', muted: '#725b4f', code: '#f6ede3' },
    { ...light, id: 'iris', name: 'Iris', bg: '#fbf8ff', side: '#f1eafd', panel: '#ffffff', raise: '#eae2f6', bubble: '#ecdefa', accent: '#73389f', fg: '#2e1f3a', muted: '#685778', code: '#f1eafb' },
    { ...light, ...raven, bg: '#f5f7f9', side: '#edf1f4', panel: '#ffffff', raise: '#e6ecf1', bubble: '#ddf1ee', accent: '#0e7468', fg: '#11161c', muted: '#46515d', code: '#eef2f5', ok: '#1a6b3c' }
  ]
}

export function contrast(a: string, b: string): number {
  function luminance(hex: string): number {
    const channel = (offset: number) => {
      const v = parseInt(hex.slice(offset, offset + 2), 16) / 255
      return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4
    }
    return 0.2126 * channel(1) + 0.7152 * channel(3) + 0.0722 * channel(5)
  }
  const x = luminance(a), y = luminance(b)
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05)
}

export function readability(t: Theme, secondaryMinimum = 4.5): string {
  for (const key of ['bg', 'side', 'panel', 'raise', 'bubble', 'code'] as const) {
    if (contrast(t.fg, t[key]) < 4.5) return `Increase contrast between Text and ${colorFields[key]} to at least 4.5:1.`
  }
  for (const key of ['bg', 'side', 'panel'] as const) {
    if (contrast(t.muted, t[key]) < secondaryMinimum) return `Increase contrast between Secondary text and ${colorFields[key]} to at least ${secondaryMinimum}:1.`
    if (contrast(t.accent, t[key]) < 3) return `Increase contrast between Accent and ${colorFields[key]} to at least 3:1.`
  }
  return ''
}

export function readingTokens(t: Theme): Record<string, string> {
  return {
    '--font-ui': fonts[t.font],
    '--chat-size': `${t.size}px`, '--chat-gap': `${t.spacing}px`, '--chat-width': `${t.width}px`,
    '--reply-font': readingFonts[t.readingFont], '--reply-weight': String(t.weight),
    '--reply-leading': String(t.leading / 100), '--paragraph-gap': `${t.paragraph}px`
  }
}

export function themeTokens(t: Theme): Record<string, string> {
  const mix = (key: string, pct: number, withColor = 'transparent') => `color-mix(in srgb, var(--${key}) ${pct}%, ${withColor})`
  const ink = contrast('#ffffff', t.accent) > contrast('#000000', t.accent) ? '#ffffff' : '#000000'
  return {
    ...Object.fromEntries(colorKeys.map(k => [`--${k}`, t[k]])),
    '--line': mix('fg', t.edge), '--rim': mix('fg', t.edge + 6), '--over': mix('fg', 5),
    '--accent-soft': mix('accent', 14, 'var(--bg)'), '--accent-line': mix('accent', 45, 'var(--bg)'),
    '--on-accent': ink, '--accent-hover': mix('accent', 92, ink === '#ffffff' ? '#000000' : '#ffffff'),
    '--radius': `${t.radius}px`, '--radius-sm': `${Math.max(0, t.radius - 2)}px`,
    ...readingTokens(t), '--radius-lg': `${Math.round(t.radius * 1.4)}px`, '--chat-radius': `${Math.round(t.radius * 2.4)}px`,
    ...(t.id === raven.id ? {
      '--font-display': fonts.Bricolage, '--radius': '9px', '--radius-sm': '7px', '--radius-lg': '12px',
      '--line': t.mode === 'dark' ? '#27303a' : '#d3dbe3', '--accent-soft': t.bubble,
      '--accent-text': t.mode === 'dark' ? '#7fd8cc' : '#0e7468',
      '--accent-line': t.mode === 'dark' ? '#2e5f59' : '#8ccbc3',
      '--faint': t.mode === 'dark' ? '#8794a3' : '#5b6774'
    } : {})
  }
}

type Collection = { dark: string; light: string; custom: Theme[] }
const blank = (): Collection => ({ dark: 'odin', light: 'odin', custom: [] })
export const isHex = (value: string): boolean => typeof value === 'string' && /^#[0-9a-f]{6}$/i.test(value)
function safe(t: Theme, secondaryMinimum = 4.5): boolean {
  return !!t && (t.mode === 'dark' || t.mode === 'light') && typeof t.id === 'string' && /^custom-[a-z0-9-]{1,60}$/.test(t.id) &&
    typeof t.name === 'string' && !!t.name.trim() && t.name.length <= 40 && typeof t.font === 'string' && Object.hasOwn(fonts, t.font) &&
    typeof t.readingFont === 'string' && Object.hasOwn(readingFonts, t.readingFont) &&
    colorKeys.every(key => isHex(t[key])) && (Object.keys(sliders) as Dimension[]).every(key =>
      Number.isFinite(t[key]) && Number.isInteger(key === 'size' ? t[key] * 2 : t[key]) &&
      t[key] >= sliders[key].min && t[key] <= sliders[key].max) && !readability(t, secondaryMinimum)
}
export function decodeThemes(raw: string | null): Collection {
  if (!raw) return blank()
  try {
    const data: Collection = JSON.parse(raw)
    const next = blank()
    if (!Array.isArray(data.custom)) return next
    for (const saved of data.custom) {
      // Older designs used the interface font for both. Preserve their font, size, width and palette.
      if (!saved) continue
      const t = { ...reading, readingFont: saved.font, ...saved as Partial<Theme> } as Theme
      // Previously saved designs allowed secondary text down to 3:1.
      if (safe(t, 3) && !next.custom.some(other => other.id === t.id)) next.custom.push(t)
    }
    for (const mode of ['light', 'dark'] as const) {
      if ([...presets[mode], ...next.custom].some(t => t.mode === mode && t.id === data[mode])) next[mode] = data[mode]
    }
    return next
  } catch { return blank() }
}
export const collection = ref(blank())
const { save: persist, status: themeStatus } = viewPreference<Collection>('themes', decodeThemes,
  JSON.stringify, next => { collection.value = next })
export { themeStatus }
export function activeTheme(mode: Mode): Theme {
  return [...presets[mode], ...collection.value.custom].find(t => t.id === collection.value[mode] && t.mode === mode) ?? presets[mode][0]!
}
export async function applyTheme(theme: Theme): Promise<boolean> {
  const next = { ...collection.value, [theme.mode]: theme.id }
  // Picking a saved palette isn't an edit. Only new or changed designs need revalidation.
  if (!presets[theme.mode].some(t => t.id === theme.id) && !next.custom.includes(theme)) {
    if (!safe(theme)) return false
    next.custom = [...next.custom.filter(t => t.id !== theme.id), { ...theme }]
  }
  return persist(next)
}
export function deleteTheme(theme: Theme): Promise<boolean> {
  const next = { ...collection.value, custom: collection.value.custom.filter(t => t.id !== theme.id) }
  if (next[theme.mode] === theme.id) next[theme.mode] = 'odin'
  return persist(next)
}
