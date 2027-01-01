<template>
  <svg class="orbit" viewBox="0 0 24 24" width="21" height="21" fill="currentColor" aria-hidden="true">
    <path d="M12 5Q12.9 11.1 19 12Q12.9 12.9 12 19Q11.1 12.9 5 12Q11.1 11.1 12 5Z" />
    <g><circle cx="12" cy="2.6" r="1.9"/><circle cx="7.2" cy="3.95" r="1.3" opacity=".62"/><circle cx="3.85" cy="7.4" r=".95" opacity=".32"/><circle cx="12" cy="21.4" r="1.55"/></g>
  </svg>
</template>

<style scoped>
.orbit { flex: none; color: var(--accent); }
.orbit g, .orbit path { transform-origin: 12px 12px; }
@media (prefers-reduced-motion: no-preference) {
  .orbit g { animation: orbit-turn 2.2s cubic-bezier(.44,.22,.52,.78) infinite; }
  .orbit path { animation: glint 2.2s ease-in-out infinite; }
}
@keyframes orbit-turn { to { transform: rotate(360deg); } }
@keyframes glint { 0%, 100% { transform: scale(.75); } 50% { transform: scale(1.05); } }
</style>
