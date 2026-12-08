import { computed, ref, watch } from 'vue'

import { defineStore } from 'pinia'

export type ThemeMode = 'light' | 'dark' | 'system'

const THEME_STORAGE_KEY = 'ad-agent:theme'

function loadTheme(): ThemeMode {
  try {
    const raw = window.localStorage.getItem(THEME_STORAGE_KEY)
    if (raw === 'light' || raw === 'dark' || raw === 'system') return raw
  } catch {
    /* localStorage 不可用时忽略 */
  }
  return 'dark'
}

export const useThemeStore = defineStore('theme', () => {
  const mode = ref<ThemeMode>(loadTheme())
  const systemDark =
    typeof window.matchMedia === 'function' ? window.matchMedia('(prefers-color-scheme: dark)') : null
  const resolved = computed<'light' | 'dark'>(() => {
    if (mode.value === 'system') return systemDark?.matches ? 'dark' : 'light'
    return mode.value
  })

  function apply(): void {
    document.documentElement.classList.toggle('dark', resolved.value === 'dark')
    document.documentElement.style.colorScheme = resolved.value
  }

  watch(resolved, apply, { immediate: true })

  watch(mode, (value) => {
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, value)
    } catch {
      /* localStorage 不可用时忽略 */
    }
  })

  if (systemDark) {
    systemDark.addEventListener('change', () => {
      if (mode.value === 'system') apply()
    })
  }

  return { mode, resolved, setMode: (value: ThemeMode) => (mode.value = value) }
})
