<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

defineProps<{ src: string; name: string }>()
const emit = defineEmits<{ close: [] }>()
const viewer = ref<HTMLDialogElement | null>(null)
const stage = ref<HTMLElement | null>(null)
const image = ref<HTMLImageElement | null>(null)
const factors = [1, 1.5, 2, 3, 4, 6, 8] as const
const level = ref(0)
const factor = computed(() => factors[level.value]!)
const fitWidth = ref('')

onMounted(() => viewer.value?.showModal?.())
onBeforeUnmount(() => viewer.value?.close?.())

async function zoomTo(index: number, point?: MouseEvent): Promise<void> {
  const box = stage.value, img = image.value
  if (!box || !img?.naturalWidth || !img.naturalHeight || index === level.value || !factors[index]) return
  const before = img.getBoundingClientRect(), frame = box.getBoundingClientRect()
  if (!before.width || !before.height) return
  const x = point?.clientX ?? frame.left + box.clientWidth / 2
  const y = point?.clientY ?? frame.top + box.clientHeight / 2
  // Use real layout dimensions, not a transform: every edge remains scrollable.
  // 1× is the smaller of native size and fit. Container units follow a window resize.
  fitWidth.value = `min(${img.naturalWidth}px, 100cqw, ${100 * img.naturalWidth / img.naturalHeight}cqh)`
  level.value = index
  await nextTick()
  if (stage.value !== box || !index) return
  const after = img.getBoundingClientRect()
  // Keep the clicked feature, or the viewport centre for toolbar zoom, in place.
  box.scrollLeft += after.left + (x - before.left) * after.width / before.width - x
  box.scrollTop += after.top + (y - before.top) * after.height / before.height - y
}

function key(event: KeyboardEvent): void {
  if (event.ctrlKey || event.metaKey || event.altKey) return
  if (event.key === '+' || event.key === '=') void zoomTo(level.value + 1)
  else if (event.key === '-') void zoomTo(level.value - 1)
  else if (event.key === '0') void zoomTo(0)
  else return
  event.preventDefault()
}

// Touch and wheel keep their native scrolling. Distinguish mouse pan from click-to-fit.
let drag: { id: number; x: number; y: number; left: number; top: number } | null = null
let moved = false
function begin(event: PointerEvent): void {
  moved = false
  const box = stage.value
  if (!box || !level.value || event.pointerType !== 'mouse' || event.button !== 0) return
  image.value?.setPointerCapture(event.pointerId)
  drag = { id: event.pointerId, x: event.clientX, y: event.clientY, left: box.scrollLeft, top: box.scrollTop }
}
function pan(event: PointerEvent): void {
  const box = stage.value
  if (!box || !drag || drag.id !== event.pointerId) return
  const dx = event.clientX - drag.x, dy = event.clientY - drag.y
  if (!moved && Math.hypot(dx, dy) < 4) return
  moved = true
  box.scrollLeft = drag.left - dx
  box.scrollTop = drag.top - dy
}
function endPan(): void { drag = null }
</script>

<template>
  <dialog ref="viewer" class="image-viewer" :aria-label="name" @click.self="emit('close')" @close="emit('close')" @keydown.stop="key" @wheel.stop @pointerdown.stop>
    <header>
      <span :title="name">{{ name }}</span>
      <button type="button" aria-label="Zoom out" title="Zoom out (−)" :disabled="!level" @click="zoomTo(level - 1)">−</button>
      <output aria-label="Zoom relative to fit">{{ factor }}×</output>
      <button type="button" aria-label="Zoom in" title="Zoom in (+)" :disabled="level === factors.length - 1" @click="zoomTo(level + 1)">+</button>
      <button type="button" title="Fit image (0)" :disabled="!level" @click="zoomTo(0)">Fit</button>
      <button type="button" aria-label="Close image" autofocus @click="emit('close')">✕</button>
    </header>
    <div ref="stage" class="image-stage" :class="{ zoom: level > 0 }" tabindex="0" @click.self="emit('close')">
      <img ref="image" :src="src" :alt="name" draggable="false" :style="level ? { width: `calc(${fitWidth} * ${factor})` } : undefined"
        @pointerdown="begin" @pointermove="pan" @lostpointercapture="endPan"
        @click="!moved && zoomTo(level ? 0 : 2, $event)" />
    </div>
  </dialog>
</template>

<style scoped>
.image-viewer { width: 100vw; height: 100dvh; max-width: none; max-height: none; margin: 0; padding: 12px; border: 0; color: white; background: transparent; }
.image-viewer[open] { display: grid; grid-template-columns: minmax(0, 1fr); grid-template-rows: auto minmax(0, 1fr); gap: 10px; }
.image-viewer::backdrop { background: rgb(8 8 10 / .9); }
header { display: flex; align-items: center; gap: 6px; padding: 4px; font-size: 14px; }
header span { margin-right: auto; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
output { min-width: 4ch; text-align: center; font-variant-numeric: tabular-nums; }
button { background: #ffffff19; color: white; border: 0; border-radius: 20px; min-width: 34px; height: 34px; padding: 0 11px; flex: none; }
button:hover:not(:disabled) { background: #ffffff30; }
button:disabled { opacity: .44; }
.image-stage { container-type: size; min-width: 0; min-height: 0; overflow: auto; display: flex; align-items: flex-start; overscroll-behavior: contain; overflow-anchor: none; }
.image-stage img { flex: none; margin: auto; max-width: 100%; max-height: 100%; cursor: zoom-in; user-select: none; }
.image-stage.zoom img { max-width: none; max-height: none; cursor: grab; }
.image-stage.zoom img:active { cursor: grabbing; }
</style>
