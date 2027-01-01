<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { state, setAppearance } from '../../store'
import Icon from '../../components/Icon.vue'
import {
  activeTheme, applyTheme, collection, colorFields, contrast, deleteTheme, fonts, isHex, presets,
  readability, readingFonts, sliders, sliderStep, themeStatus, themeTokens, type ColorKey, type Dimension, type Mode, type Theme
} from '../../themes'

const mode = computed<Mode>(() => state.dark ? 'dark' : 'light')
const chosen = computed(() => activeTheme(mode.value))
const custom = computed(() => collection.value.custom.filter(t => t.mode === mode.value))
const modes = ['system', 'light', 'dark'] as const
const sections: { title: string; fields: ColorKey[] }[] = [
  { title: 'Surfaces', fields: ['bg', 'side', 'panel', 'raise', 'bubble', 'code'] },
  { title: 'Text & accents', fields: ['fg', 'muted', 'accent', 'ok', 'warn', 'bad'] },
  { title: 'Syntax highlighting', fields: ['hl-keyword', 'hl-string', 'hl-title', 'hl-constant', 'hl-comment'] }
]
const dimensions = Object.keys(sliders) as Dimension[]
const draft = ref<Theme | null>(null)
const original = ref<Theme | null>(null)
const hexDrafts = ref<Partial<Record<ColorKey, string>>>({})
const nameField = ref<HTMLInputElement | null>(null)
const newButton = ref<HTMLButtonElement | null>(null)
const busy = ref(false)
const notice = ref('')
const error = ref('')
const removeId = ref('')
const storageError = 'Could not save your themes to your profile.'
const validation = computed(() => {
  if (!draft.value) return ''
  if (!draft.value.name.trim()) return 'Give the theme a name.'
  if (Object.keys(hexDrafts.value).length) return 'Enter a six-digit hex color, for example #8DD8FF.'
  const name = draft.value.name.trim().toLowerCase()
  if ([...presets[draft.value.mode], ...collection.value.custom].some(t => t.mode === draft.value?.mode && t.id !== draft.value?.id && t.name.toLowerCase() === name)) return 'That name is already in use for this mode.'
  return readability(draft.value)
})
async function switchMode(value: typeof modes[number]): Promise<void> {
  if (busy.value || draft.value) return
  busy.value = true; notice.value = ''; error.value = ''; removeId.value = ''
  try {
    await setAppearance(value)
    if (state.appearance !== value) error.value = 'Could not change appearance.'
  } catch { error.value = 'Could not change appearance.' }
  finally { busy.value = false }
}
function begin(theme: Theme, copy: boolean): void {
  error.value = ''; notice.value = ''; removeId.value = ''
  original.value = { ...theme }
  if (copy) {
    original.value.id = `custom-${crypto.randomUUID()}`
    original.value.name = `${theme.name.slice(0, 32)} copy`
  }
  reset()
  void nextTick(() => { nameField.value?.focus?.(); nameField.value?.select?.() })
}
function reset(): void {
  hexDrafts.value = {}; error.value = ''
  if (original.value) draft.value = { ...original.value }
}
function leave(): void {
  original.value = null; draft.value = null; hexDrafts.value = {}; error.value = ''
  void nextTick(() => newButton.value?.focus?.())
}
function color(key: ColorKey, event: Event): void {
  if (!draft.value) return
  const raw = (event.target as HTMLInputElement).value.trim()
  const value = raw.startsWith('#') ? raw : `#${raw}`
  if (!isHex(value)) { hexDrafts.value[key] = raw; return }
  delete hexDrafts.value[key]
  draft.value[key] = value
}
function adjust(key: Dimension, event: Event): void {
  if (draft.value) draft.value[key] = (event.target as HTMLInputElement).valueAsNumber
}
function nameInput(event: Event): void {
  if (draft.value) draft.value.name = (event.target as HTMLInputElement).value
}
function fontInput(event: Event): void {
  const font = (event.target as HTMLSelectElement).value
  if (draft.value && Object.hasOwn(fonts, font)) draft.value.font = font as Theme['font']
}
function readingInput(event: Event): void {
  const font = (event.target as HTMLSelectElement).value
  if (draft.value && Object.hasOwn(readingFonts, font)) draft.value.readingFont = font as Theme['readingFont']
}
async function use(theme: Theme | null): Promise<void> {
  const design = draft.value
  if (!theme || (design && validation.value)) return
  notice.value = ''; error.value = ''; removeId.value = ''
  const sent = design ? { ...design, name: design.name.trim() } : theme
  const snapshot = JSON.stringify(design)
  if (!await applyTheme(sent) || themeStatus.value !== 'saved' || draft.value !== design) return
  // Don't close the designer over edits made while the profile write was pending.
  if (design && (validation.value || JSON.stringify(design) !== snapshot)) return
  notice.value = `${sent.name} saved for ${sent.mode} mode.`
  if (design) leave()
}
async function remove(theme: Theme): Promise<void> {
  notice.value = ''; error.value = ''
  removeId.value = ''
  if (!await deleteTheme(theme) || themeStatus.value !== 'saved' || draft.value) return
  notice.value = `${theme.name} deleted.`
  void nextTick(() => newButton.value?.focus?.())
}
</script>

<template>
  <div class="studio">
    <template v-if="!draft">
      <div class="studio-line">
        <h3>Appearance</h3>
        <div class="settings-segmented" role="group" aria-label="Appearance mode">
          <button v-for="m in modes" :key="m" :disabled="busy" :aria-pressed="state.appearance === m" @click="switchMode(m)">{{ m }}</button>
        </div>
      </div>
      <div class="studio-line"><h3>{{ mode === 'dark' ? 'Dark' : 'Light' }} palettes</h3><span>{{ chosen.name }} selected</span></div>
      <div class="palettes">
        <div v-for="t in [...presets[mode], ...custom]" :key="t.id" class="tile">
          <button class="palette-pick" :aria-pressed="chosen.id === t.id" :disabled="busy" @click="use(t)">
            <span class="miniature" :style="themeTokens(t)" aria-hidden="true">
              <span class="mini-rail"><i/><i/><i/></span>
              <span class="mini-chat"><b/><i/><i/><span class="mini-box"><i/></span></span>
            </span>
            <span class="palette-name">{{ t.name }}<Icon v-if="chosen.id === t.id" name="check" :size="16" /></span>
          </button>
          <div v-if="t.id.startsWith('custom-')" class="tile-actions">
            <template v-if="removeId === t.id"><button class="remove" @click="remove(t)">Confirm delete</button><button @click="removeId = ''">Cancel</button></template>
            <template v-else>
              <button :aria-label="`Edit ${t.name}`" @click="begin(t, false)">Edit</button>
              <button :aria-label="`Copy ${t.name}`" @click="begin(t, true)">Copy</button>
              <button class="remove" :aria-label="`Delete ${t.name}`" @click="removeId = t.id"><Icon name="trash" :size="14"/></button>
            </template>
          </div>
        </div>
        <button id="design-theme" ref="newButton" class="new-theme" :disabled="busy" @click="begin(chosen, true)">
          <Icon name="plus" :size="21" />Design a theme<small>Start with {{ chosen.name }}</small>
        </button>
      </div>
      <p class="hint">The sun and moon button in chat switches between your saved light and dark palettes. Select Odin to restore the original look.</p>
    </template>
    <template v-else>
      <div class="studio-line">
        <h3>Theme designer · {{ draft.mode }}</h3>
        <button class="ghost" @click="leave">Cancel</button>
      </div>
      <label class="theme-name">Name<input ref="nameField" :value="draft.name" maxlength="40" @input="nameInput" /></label>
      <div class="sticky-sample">
        <div class="sample" :style="themeTokens(draft)" aria-label="Theme preview">
          <div class="sample-rail"><strong>Odin</strong><span>Recent</span><b>Home server</b></div>
          <div class="sample-body">
            <span class="sample-question">How’s the server?</span>
            <div class="sample-reply"><span><i/> All systems healthy.</span><span>The backup finished at 03:20.</span></div>
            <code><span>const</span> <b>status</b> = <em>"online"</em> <small>// <strong>200</strong> OK</small></code>
            <div class="sample-input">Message Odin <span><Icon name="send" :size="14" /></span></div>
          </div>
        </div>
        <div class="studio-line controls">
          <span>{{ contrast(draft.fg, draft.bg).toFixed(1) }}:1 text contrast</span>
          <button class="ghost" @click="reset">Reset edits</button>
          <button class="primary" :disabled="!!validation || themeStatus === 'saving'" @click="use(draft)">Save &amp; apply</button>
        </div>
        <p v-if="validation || themeStatus === 'failed'" class="warn" role="status">{{ validation || storageError }}</p>
      </div>
      <section v-for="section in sections" :key="section.title">
        <h3>{{ section.title }}</h3>
        <div class="swatches">
          <div v-for="key in section.fields" :key="key" class="swatch" role="group" :aria-label="colorFields[key]">
            <span>{{ colorFields[key] }}</span>
            <input type="color" :aria-label="`${colorFields[key]} color`" :value="draft[key]" @input="color(key, $event)" />
            <input type="text" spellcheck="false" :aria-label="`${colorFields[key]} hex`" :aria-invalid="hexDrafts[key] !== undefined" maxlength="7" :value="hexDrafts[key] ?? draft[key]" @input="color(key, $event)" />
          </div>
        </div>
      </section>
      <section>
        <h3>Typography &amp; layout</h3>
        <label class="adjust">Interface font<select :value="draft.font" @change="fontInput"><option v-for="(_, key) in fonts" :key="key" :value="key">{{ key }}</option></select></label>
        <label class="adjust">Reply font<select :value="draft.readingFont" @change="readingInput"><option v-for="(_, key) in readingFonts" :key="key" :value="key">{{ key }}</option></select></label>
        <label v-for="key in dimensions" :key="key" class="adjust">{{ sliders[key].label }}
          <input :value="draft[key]" type="range" :aria-label="sliders[key].label" :min="sliders[key].min" :max="sliders[key].max" :step="sliderStep(key)" @input="adjust(key, $event)" />
          <output>{{ draft[key] }}{{ sliders[key].unit }}</output>
        </label>
      </section>
    </template>
    <p v-if="!draft && (error || themeStatus === 'failed')" role="alert" class="warn">{{ error || storageError }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
  </div>
</template>

<style scoped>
.studio { font-size: 13px; }
.studio-line, .palette-name, .tile-actions, .theme-name, .adjust, .sample-input { display: flex; align-items: center; gap: 9px; }
.studio-line { justify-content: space-between; flex-wrap: wrap; margin: 22px 0 12px; }
h3 { font-weight: 550; font-size: 15px; margin: 0; }
.studio-line > span, .hint, .tile-actions button, .new-theme small { color: var(--muted); font-size: 12px; }
.settings-segmented button { text-transform: capitalize; padding: 6px 12px; }
.settings-segmented button[aria-pressed=true] { color: var(--on-accent); }
.palettes { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 172px), 1fr)); gap: 16px; }
.palette-pick, .new-theme { width: 100%; background: none; padding: 5px; border-radius: 14px; border: 1px solid var(--line); text-align: left; }
.palette-pick:hover, .new-theme:hover { background: var(--over); border-color: var(--rim); }
.palette-pick[aria-pressed=true] { border-color: var(--accent); background: var(--accent-soft); }
.palette-name { justify-content: space-between; padding: 8px 7px 4px; font-size: 13px; overflow-wrap: anywhere; font-weight: 550; }
.palette-name svg, .new-theme svg { color: var(--accent); flex: none; }
.new-theme { display: flex; flex-direction: column; min-height: 135px; align-items: center; justify-content: center; gap: 6px; border-style: dashed; border-color: var(--rim); text-align: center; align-self: start; }
.new-theme small { overflow-wrap: anywhere; max-width: 100%; }
.tile-actions { gap: 4px; margin-top: 3px; flex-wrap: wrap; }
.tile-actions button { padding: 5px 8px; border-radius: 7px; background: none; border: none; display: flex; }
.tile-actions button:hover { color: var(--fg); background: var(--over); }
.tile-actions .remove { margin-left: auto; color: var(--bad); }
.miniature, .sample { display: grid; grid-template-columns: 25% minmax(0, 1fr); overflow: hidden; background: var(--bg); color: var(--fg); border-radius: 9px; border: 1px solid var(--line); }
.miniature { height: 90px; }
.miniature i, .miniature b { display: block; border-radius: var(--radius); }
.mini-rail, .sample-rail { background: var(--side); border-right: 1px solid var(--line); }
.mini-rail { padding: 11px 6px; }
.mini-rail i, .mini-chat > i { height: 3px; background: var(--muted); margin: 0 0 6px; opacity: .48; }
.mini-rail i:first-child { width: 40%; margin-bottom: 12px; background: var(--accent); opacity: 1; }
.mini-chat { padding: 10px 12px; }
.mini-chat b { background: var(--bubble); width: 65%; margin: 0 0 9px auto; height: 13px; }
.mini-chat > i { background: var(--fg); width: 85%; }
.mini-chat > i + i { width: 52%; }
.mini-box { display: flex; justify-content: flex-end; background: var(--panel); border: 1px solid var(--rim); border-radius: var(--radius); margin-top: 11px; padding: 5px; }
.mini-box i { height: 8px; width: 8px; background: var(--accent); border-radius: 50%; }
.theme-name input, .swatch input[type=text] { background: var(--panel); border: 1px solid var(--rim); padding: 7px 10px; border-radius: var(--radius); min-width: 0; }
.theme-name input { flex: 1; }
.sticky-sample { position: sticky; z-index: 1; top: 0; background: var(--bg); padding: 14px 0 8px; border-bottom: 1px solid var(--line); }
.sample { font-family: var(--font-ui); grid-template-columns: 23% minmax(0,1fr); border-radius: var(--radius-lg); }
.sample-rail { padding: 15px; display: flex; flex-direction: column; gap: 16px; overflow: hidden; }
.sample-rail span, .sample-input { color: var(--muted); }
.sample-rail b { background: var(--raise); padding: 6px; border-radius: var(--radius); font-weight: 500; }
.sample-body { display: grid; grid-template-columns: minmax(0, 1fr); width: min(94%, calc(var(--chat-width) * .45)); margin: 0 auto; padding: 14px 0; font-size: calc(var(--chat-size) * .85); gap: calc(var(--chat-gap) * .36); }
.sample-question { justify-self: end; padding: 5px 12px; background: var(--bubble); border-radius: var(--chat-radius); }
.sample-reply { display: grid; gap: calc(var(--paragraph-gap) * .75); font-family: var(--reply-font); font-weight: var(--reply-weight); line-height: var(--reply-leading); }
.sample-body i { display: inline-block; background: var(--ok); width: 7px; height: 7px; border-radius: 50%; }
.sample code { font-size: 12px; background: var(--code); padding: 6px 10px; border-radius: var(--radius-sm); overflow-wrap: anywhere; }
.sample code span { color: var(--hl-keyword); } .sample code b { color: var(--hl-title); }
.sample code em { color: var(--hl-string); font-style: normal; } .sample code small { color: var(--hl-comment); } .sample code strong { color: var(--hl-constant); }
.sample-input { justify-content: space-between; padding: 6px 9px 6px 14px; border: 1px solid var(--rim); background: var(--panel); border-radius: var(--chat-radius); }
.sample-input span { display: grid; place-items: center; background: var(--accent); color: var(--on-accent); width: 24px; height: 24px; border-radius: 50%; }
.controls { margin: 10px 0 2px; justify-content: flex-end; }
.controls span { margin-right: auto; }
.sticky-sample p { margin: 6px 0; }
section h3 { margin: 20px 0 10px; }
.swatches { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 175px), 1fr)); gap: 9px; }
.swatch { display: grid; grid-template-columns: 30px 1fr; gap: 6px 9px; border: 1px solid var(--line); padding: 10px 12px; border-radius: var(--radius-lg); }
.swatch span { grid-column: 1 / -1; color: var(--muted); font-size: 12px; }
.swatch input[type=color] { width: 30px; height: 30px; cursor: pointer; border: none; padding: 0; background: transparent; }
.swatch input::-webkit-color-swatch-wrapper { padding: 0; }
.swatch input::-webkit-color-swatch { border: 1px solid var(--rim); border-radius: var(--radius-sm); }
.swatch input[type=text] { font: 12px var(--font-mono); width: 100%; padding: 5px 7px; }
.swatch input[aria-invalid=true] { border-color: var(--bad); }
.adjust { padding: 12px 0; border-top: 1px solid var(--line); }
.adjust input, .adjust select { margin-left: auto; width: 44%; min-width: 0; accent-color: var(--accent); }
output { width: 54px; text-align: right; font-variant-numeric: tabular-nums; color: var(--muted); }
.theme-name, .swatch, .adjust { scroll-margin-block-start: 330px; }
@container (max-width: 480px) { .sample { grid-template-columns: 1fr; } .sample-rail { display: none; } }
@media (max-height: 730px), (max-width: 760px) { .sticky-sample { position: static; } .theme-name, .swatch, .adjust { scroll-margin-block-start: 12px; } }
</style>
