<script setup lang="ts">
// The app's outline icons: 24-unit strokes in the current text colour. Always decorative; the control carries the name.
import { computed } from 'vue'

type IconName = 'rune' | 'chats' | 'work' | 'settings' | 'sun' | 'moon' | 'person' | 'info' | 'plus' | 'search' | 'attach'
  | 'send' | 'stop' | 'mic' | 'compose' | 'folder' | 'trash' | 'sidebar' | 'chevron' | 'check' | 'gear'
  | 'expand' | 'shrink' | 'close' | 'refresh' | 'mouse' | 'shield' | 'photo' | 'code' | 'server' | 'doc'

const props = withDefaults(defineProps<{ name: IconName; size?: number; stroke?: number }>(), { size: 20, stroke: 2 })

// Each icon is a list of path data; `c:x,y,r` is a circle.
const ICONS: Record<IconName, string[]> = {
  expand: ['M14 4h6v6m0-6-6 6M10 20H4v-6m0 6 6-6'],
  shrink: ['M20 4l-6 6m6 0h-6V4M4 20l6-6m-6 0h6v6'],
  close: ['M5 5l14 14M5 19 19 5'], refresh: ['M20 5v6h-6M20 11a8 8 0 1 0-2 6'],
  mouse: ['M5 9a7 7 0 0 1 14 0v6a7 7 0 0 1-14 0ZM12 6v4'],
  shield: ['M4 5l8-3 8 3v6q0 7-8 11-8-4-8-11Z', 'm9 12 2 2 4-5'],
  photo: ['M5 3h14q2 0 2 2v14q0 2-2 2H5q-2 0-2-2V5q0-2 2-2Z', 'c:9,9,2', 'm3 18 5-5 3 3 5-6 5 5'],
  code: ['m7 7-5 5 5 5M17 7l5 5-5 5M14 4l-4 16'],
  server: ['M3 4h18v6H3ZM3 14h18v6H3ZM7 7h1M7 17h1'],
  doc: ['M5 2h10l4 4v16H5ZM9 10h6M9 14h6M9 18h3'],
  sidebar: ['M5 4h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Z', 'M9 4v16'],
  folder: ['M3 7a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z'],
  compose: ['M12 5H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-7', 'M10 11 19 2l3 3-9 9-4 1Z'],
  trash: ['M3 6h18M9 6V3h6v3M5 6l1 14h12l1-14M10 10v6m4-6v6'],
  chevron: ['m9 6 6 6-6 6'], check: ['M5 12l5 5 9-10'],
  gear: ['c:12,12,3','M10 2h4l.6 2.6 2 .9 2.4-1.1 2 3.4-1.9 1.8v4.8l1.9 1.8-2 3.4-2.4-1.1-2 .9L14 22h-4l-.6-2.6-2-.9L5 19.6l-2-3.4 1.9-1.8V9.6L3 7.8l2-3.4 2.4 1.1 2-.9Z'],
  // Odin's mark: the Ansuz rune.
  rune: ['M8 3v18', 'M8 4.5l8 5', 'M8 10.5l8 5'],
  chats: ['M4 6.5A2.5 2.5 0 0 1 6.5 4h11A2.5 2.5 0 0 1 20 6.5v7a2.5 2.5 0 0 1-2.5 2.5H9.5L4 20Z'],
  work: ['M3 12h4l2.5-6.5 5 13 2.5-6.5H21'],
  settings: ['M4 7h9', 'M17 7h3', 'M4 17h3', 'M11 17h9', 'c:15,7,2', 'c:9,17,2'],
  sun: ['c:12,12,4', 'M12 2.5v2', 'M12 19.5v2', 'M2.5 12h2', 'M19.5 12h2', 'M5.3 5.3l1.4 1.4', 'M17.3 17.3l1.4 1.4',
    'M5.3 18.7l1.4-1.4', 'M17.3 6.7l1.4-1.4'],
  moon: ['M20 14.6A8.5 8.5 0 1 1 9.4 4a6.6 6.6 0 0 0 10.6 10.6Z'],
  person: ['c:12,8.5,3.8', 'M4.8 20a7.2 7.2 0 0 1 14.4 0'],
  info: ['c:12,12,8.5', 'M12 11v5', 'M12 7.8v.01'],
  plus: ['M12 5v14', 'M5 12h14'],
  search: ['c:11,11,6.5', 'M20.5 20.5l-4.7-4.7'],
  attach: ['M16.5 7.5l-7.3 7.3a1.9 1.9 0 0 0 2.7 2.7l7.4-7.4a3.9 3.9 0 0 0-5.5-5.5l-7.6 7.6a5.9 5.9 0 0 0 8.4 8.4L20 15.2'],
  send: ['M12 19V5', 'M5.5 11.5L12 5l6.5 6.5'],
  stop: ['M7.5 7.5h9v9h-9Z'],
  mic: ['M9 6a3 3 0 0 1 6 0v5a3 3 0 0 1-6 0Z', 'M5.5 11a6.5 6.5 0 0 0 13 0', 'M12 17.5V21']
}

const shapes = computed(() => ICONS[props.name].map((shape) => {
  if (!shape.startsWith('c:')) return { kind: 'path' as const, d: shape }
  const [cx, cy, r] = shape.slice(2).split(',').map(Number)
  return { kind: 'circle' as const, cx, cy, r }
}))
</script>

<template>
  <svg
    class="icon"
    :width="size"
    :height="size"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    :stroke-width="stroke"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
    focusable="false"
  >
    <template v-for="(shape, index) in shapes" :key="index">
      <path v-if="shape.kind === 'path'" :d="shape.d" />
      <circle v-else :cx="shape.cx" :cy="shape.cy" :r="shape.r" />
    </template>
  </svg>
</template>
