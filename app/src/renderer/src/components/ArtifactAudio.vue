<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import type { ArtifactRef } from '../../../shared/api'
import { odin } from '../bridge'

// FileCard keys the player by reference and removes it when the file becomes unavailable.
const props = defineProps<{ artifact: ArtifactRef }>()
const preview = ref<HTMLElement>()
const player = ref<HTMLAudioElement>()
const source = ref<string>()
const failed = ref(false)
let observer: IntersectionObserver | undefined
let disposed = false

function release(): void {
  if (source.value) URL.revokeObjectURL(source.value)
  source.value = undefined
}

function fail(): void {
  release()
  failed.value = true
}

async function load(): Promise<void> {
  try {
    const { ref, mime } = props.artifact
    const answer = await odin.fetchArtifact(ref, 'audio')
    if (disposed) return
    if (!answer.ok) return fail()
    const type = /^audio\/x-wav(?:;|$)/i.test(mime) ? 'audio/wav' : mime
    source.value = URL.createObjectURL(new Blob([new Uint8Array(answer.result.data)], { type }))
  } catch {
    if (!disposed) fail()
  }
}

onMounted(() => {
  // Opening a long conversation must not fetch every multi-megabyte recording in its history.
  if (typeof IntersectionObserver === 'undefined') return void load()
  observer = new IntersectionObserver((entries) => {
    if (!observer || !entries.some((entry) => entry.isIntersecting)) return
    observer.disconnect()
    observer = undefined
    void load()
  })
  observer.observe(preview.value!)
})

onBeforeUnmount(() => {
  disposed = true
  observer?.disconnect()
  observer = undefined
  player.value?.pause?.()
  release()
})
</script>

<template>
  <div ref="preview" class="audio-preview">
    <!-- Keep seeking and volume keys in the player rather than scrolling conversation history. -->
    <audio v-if="source" ref="player" controls controlslist="nodownload" preload="metadata" :src="source"
      :aria-label="`Play ${artifact.name}`" @keydown.home.end.up.down.space.stop @error="fail" />
    <span class="file-status" role="status" aria-atomic="true">
      <template v-if="failed">Can’t play {{ artifact.name }} here. Try Open or Save as…</template>
      <template v-else-if="!source">Loading {{ artifact.name }}…</template>
    </span>
  </div>
</template>

<style scoped>
.audio-preview { flex: 0 0 100%; min-width: 0; min-height: 36px; overflow-wrap: anywhere; }
audio { display: block; width: 100%; min-width: 0; height: 36px; }
audio:focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; }
</style>
