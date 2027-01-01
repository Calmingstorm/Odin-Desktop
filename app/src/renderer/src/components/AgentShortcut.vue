<script setup lang="ts">
import type { WorkItem } from '../../../shared/api'
import { isActive, showAgents } from '../stores/work'
import AgentMark from './AgentMark.vue'
import Icon from './Icon.vue'
import { computed } from 'vue'

const props = defineProps<{ agents: WorkItem[]; turn: string }>()
const running = computed(() => props.agents.filter(isActive).length)
</script>
<template>
  <button v-if="agents.length" class="agent-shortcut" :title="agents.map(item => item.title).join(', ')"
    @click="showAgents(turn, agents.length === 1 ? agents[0]?.id : '')">
    <span class="stack"><AgentMark v-for="item of agents.slice(0, 3)" :key="item.id" :title="item.title" :size="26" /></span>
    <strong>{{ agents.length }} {{ agents.length === 1 ? 'agent' : 'agents' }}</strong>
    <span v-if="running">{{ running }} running</span><Icon name="chevron" :size="13" />
  </button>
</template>
<style scoped>
.agent-shortcut { display: flex; align-items: center; gap: 8px; padding: 4px; background: transparent; color: var(--muted); font-size: 13px; border: 0; border-radius: 12px; margin: 8px 0; }
.agent-shortcut:hover { background: var(--over); color: var(--accent-text); }
.stack { display: flex; padding-left: 5px; }
.agent-mark { margin-left: -5px; box-shadow: 0 0 0 2px var(--bg); }
strong { color: var(--fg); font-weight: 600; }
</style>
