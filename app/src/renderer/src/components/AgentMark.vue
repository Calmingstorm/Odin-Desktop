<script setup lang="ts">
import { computed } from 'vue'
import Icon from './Icon.vue'

const props = withDefaults(defineProps<{ title: string; size?: number }>(), { size: 36 })
const mark = computed(() => {
  const name = props.title.toLowerCase()
  if (/scroll|mouse|click|pointer/.test(name)) return 'mouse'
  if (/image|zoom|photo|vision|media/.test(name)) return 'photo'
  if (/effort|slider|config|setting|theme/.test(name)) return 'settings'
  if (/audit|archive|backup|secur|safety|verif/.test(name)) return 'shield'
  // Never a check mark: beside a running agent it reads as finished.
  if (/search|research|investig|explor|test|review|check|qa\b/.test(name)) return 'search'
  if (/server|infra|network|disk|deploy/.test(name)) return 'server'
  if (/doc|writ|read|summar/.test(name)) return 'doc'
  if (/code|fix|implement|build|patch|refactor/.test(name)) return 'code'
  return 'rune'
})
</script>
<template>
  <span class="agent-mark" :data-icon="mark" :style="{ width: `${size}px`, height: `${size}px` }" aria-hidden="true">
    <Icon :name="mark" :size="Math.round(size * .51)" :stroke="1.7" />
  </span>
</template>
<style scoped>
.agent-mark { display: inline-grid; place-items: center; flex: none; border-radius: 50%; color: var(--accent-text); background: color-mix(in srgb, currentColor 13%, var(--side)); }
[data-icon=photo], [data-icon=server], [data-icon=doc] { color: var(--hl-constant); }
[data-icon=settings], [data-icon=code] { color: var(--ok); }
[data-icon=shield], [data-icon=search] { color: var(--gold-text); }
</style>
