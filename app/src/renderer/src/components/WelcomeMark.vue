<script setup lang="ts">
import { computed } from 'vue'
import appIcon from '../../../../resources/icon.svg'
import { personalityPicture, pictureFailed } from '../stores/display-profile'

withDefaults(defineProps<{ size?: number }>(), { size: 52 })
const picture = computed(() => personalityPicture())
function failed(event: Event): void {
  const src = (event.target as HTMLImageElement).getAttribute('src')
  if (src && src !== appIcon) pictureFailed(src)
}
</script>

<template>
  <img v-if="picture" :key="picture" class="personality-avatar" :src="picture" :width="size" :height="size" alt="" @error="failed" />
  <img v-else class="app-icon" :src="appIcon" :width="size" :height="size" alt="" />
</template>

<style scoped>
.personality-avatar { border-radius: 50%; object-fit: cover; }
</style>
