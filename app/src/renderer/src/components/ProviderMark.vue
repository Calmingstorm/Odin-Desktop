<script setup lang="ts">
import type { ModelProvider } from '../model-picker'
defineProps<{ provider: ModelProvider; router?: boolean }>()
</script>

<template>
  <svg class="provider-mark" width="19" height="19" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none" aria-hidden="true">
    <g v-if="provider === 'codex'">
      <path v-for="n in 6" :key="n" :transform="`rotate(${60*n} 12 12)`" d="M9.3 13.56V6.82l4.47-2.58a5.63 5.63 0 0 1 8.29 6.26" />
    </g>
    <g v-else-if="provider === 'ollama'">
      <path d="M6 9Q3 3 6 1.8Q8 1.2 9.7 6.4Q12 5.6 14.3 6.4Q16 1.2 18 1.8Q21 3 18 9Q21 12 20 17Q18.6 22 12 22Q5.4 22 4 17Q3 12 6 9Z" />
      <path d="M8 12v.5m8-.5v.5M11 16h2m-1 0v1.5m-2 1q2-1.6 4 0" />
    </g>
    <path v-else-if="router" d="M2 12h3c6 0 6-7 12-7h4m-4-3 4 3-4 3M5 12c6 0 6 7 12 7h4m-4-3 4 3-4 3" />
    <g v-else><rect x="2" y="3" width="20" height="18" rx="5"/><path d="m6 15 2.5-6 2.5 6m-4-2h3m4 2V9h2a2 2 0 0 1 0 4h-2"/></g>
  </svg>
</template>

<style scoped>
.provider-mark { flex: none; color: currentColor; }
</style>
