import { computed, ref, watch } from 'vue'

import { defineStore } from 'pinia'

import { usePreferencesStore } from '@/stores/preferences'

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
  const preferences = usePreferencesStore()
  const mode = ref<ThemeMode>(preferences.prefs.theme ?? loadTheme())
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
    // 首屏预涂镜像：index.html 启动时读取，避免刷新闪主题；权威值在数据库
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, value)
    } catch {
      /* localStorage 不可用时忽略 */
    }
    if (preferences.prefs.theme !== value) preferences.set({ theme: value })
  })

  // 数据库偏好加载完成后覆盖当前主题
  watch(
    () => preferences.prefs.theme,
    (value) => {
      if ((value === 'light' || value === 'dark' || value === 'system') && value !== mode.value) {
        mode.value = value
      }
    },
  )

  if (systemDark) {
    systemDark.addEventListener('change', () => {
      if (mode.value === 'system') apply()
    })
  }

  return { mode, resolved, setMode: (value: ThemeMode) => (mode.value = value) }
})
