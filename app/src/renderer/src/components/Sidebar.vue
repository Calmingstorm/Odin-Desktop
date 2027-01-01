<script setup lang="ts">
import { computed } from 'vue'
import Icon from './Icon.vue'
import WelcomeMark from './WelcomeMark.vue'
import { openSettings, state } from '../store'
import { assistantName } from '../assistant-name'
import { pictureFailed, userName, userPicture } from '../stores/display-profile'
import { activeCount, work } from '../stores/work'
import { shortcutLabel } from '../shortcuts'

const emit = defineEmits<{ collapse: []; navigate: [] }>()
const active = computed(() => activeCount())
const name = computed(() => assistantName())
function toggleWork(): void {
  work.open = state.view !== 'chat' || !work.open
  if (work.open) { work.selected = ''; work.turn = ''; work.tab = 'auto' }
  state.view = 'chat'
  emit('navigate')
}
</script>

<template>
  <aside class="sidebar" :aria-label="name">
    <div class="sidebar-head">
      <span class="rail-mark" aria-hidden="true"><WelcomeMark :size="32" /></span>
      <span class="profile-name" :title="name">{{ name }}</span>
      <button class="icon-btn close-sidebar" aria-label="Close sidebar" title="Close sidebar" @click="emit('collapse')"><Icon name="sidebar" :size="18" :stroke="1.7" /></button>
    </div>
    <slot />
    <button class="side-action work-toggle" :aria-label="active ? `Work, ${active} active` : 'Work'" :aria-expanded="work.open" title="Agents, tasks, loops, processes and schedules" @click="toggleWork">
      <Icon name="work" :size="18" /> Work <span v-if="active" class="side-count">{{ active }}</span>
    </button>
    <div class="profile-row">
      <span class="profile-picture" aria-hidden="true">
        <img v-if="userPicture()" :src="userPicture()!" alt="" @error="pictureFailed(userPicture()!)" />
        <template v-else>{{ userName().slice(0, 1).toUpperCase() }}</template>
      </span>
      <span class="profile-name">{{ userName() }}</span>
      <button class="icon-btn settings-toggle" aria-label="Settings" :title="`Settings (${shortcutLabel(',')})`" @click="openSettings()"><Icon name="gear" :size="18" :stroke="1.7" /></button>
    </div>
  </aside>
</template>

<style scoped>
.sidebar-head .profile-name { min-width: 0; font-family: var(--font-display); }
</style>
