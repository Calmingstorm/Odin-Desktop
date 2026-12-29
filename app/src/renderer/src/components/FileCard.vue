<script setup lang="ts">
import { computed, ref } from 'vue'
import { odin } from '../bridge'
import { INLINE_AUDIO_BYTES, type ArtifactRef } from '../../../shared/api'
import ArtifactAudio from './ArtifactAudio.vue'

const props = defineProps<{ artifact: ArtifactRef; /** Only the buttons, under an image already on screen. */ actionsOnly?: boolean }>()
const busy = ref(false)
const status = ref('')

const playable = computed(() => {
  const a = props.artifact
  return !props.actionsOnly && a.available && a.kind === 'file' && a.size > 0 && a.size <= INLINE_AUDIO_BYTES &&
    /^audio\//i.test(a.mime)
})

const extension = computed(() => props.artifact.name.split('.').pop()?.slice(0, 4).toUpperCase() || 'FILE')
const size = computed(() => {
  const bytes = props.artifact.size
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
})

async function act(kind: 'open' | 'save' | 'reveal'): Promise<void> {
  if (busy.value || !props.artifact.available) return
  busy.value = true
  const params = { ref: props.artifact.ref, name: props.artifact.name }
  status.value = `${kind === 'save' ? 'Saving' : kind === 'open' ? 'Opening' : 'Locating'} ${params.name}…`
  try {
    const result =
      kind === 'open'
        ? await odin.openArtifact(params)
        : kind === 'save'
          ? await odin.saveArtifact(params)
          : await odin.revealArtifact(params)
    if (!result.ok) status.value = `${params.name}: ${result.error.message}`
    else if (kind === 'save') {
      status.value = (result.result as { saved: boolean }).saved ? `Saved ${params.name}.` : `Save cancelled for ${params.name}.`
    } else status.value = `${kind === 'open' ? 'Opened' : 'Shown in folder:'} ${params.name}.`
  } catch {
    status.value = `Could not ${kind} ${params.name}. Try again.`
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div :class="['file-card', { unavailable: !artifact.available, 'actions-only': actionsOnly, playable }]">
    <span v-if="!actionsOnly" class="file-icon" aria-hidden="true">{{ extension }}</span>
    <div v-if="!actionsOnly" class="file-body">
      <span class="file-name" :title="artifact.name">{{ artifact.name }}</span>
      <span class="file-meta">{{ artifact.available ? `${size} · ${artifact.mime}` : 'No longer available' }}</span>
    </div>
    <ArtifactAudio v-if="playable" :key="artifact.ref" :artifact="artifact" />
    <span class="file-status" role="status" aria-atomic="true">{{ status }}</span>
    <div class="file-actions">
      <button type="button" class="ghost" :aria-disabled="busy || !artifact.available" :aria-label="`Open ${artifact.name}`" title="Open with your default app" @click="act('open')">Open</button>
      <button type="button" class="ghost" :aria-disabled="busy || !artifact.available" :aria-label="`Save as… ${artifact.name}`" @click="act('save')">Save as…</button>
      <button type="button" class="ghost" :aria-disabled="busy || !artifact.available" :aria-label="`Show in folder: ${artifact.name}`" @click="act('reveal')">Show in folder</button>
    </div>
  </div>
</template>

<style scoped>
.playable .file-actions { max-width: 100%; margin-left: auto; }
.playable .file-meta, .playable .file-status { overflow-wrap: anywhere; }
</style>
