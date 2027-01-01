import { createApp, watchEffect } from 'vue'
import App from './App.vue'
import { state } from './store'
import { activeTheme, readingTokens, themeTokens } from './themes'
import './styles.css'

// Set only the theme variables we own, including for top-layer dialogs. The
// untouched Odin palette follows Electron's native colour scheme as before.
let previous: string[] = []
watchEffect(() => {
  const theme = activeTheme(state.dark ? 'dark' : 'light')
  const tokens = theme.id === 'odin' ? readingTokens(theme) : themeTokens(theme)
  const root = document.documentElement.style
  previous.forEach(key => root.removeProperty(key))
  for (const [key, value] of Object.entries(tokens)) root.setProperty(key, value)
  previous = Object.keys(tokens)
})

createApp(App).mount('#app')
