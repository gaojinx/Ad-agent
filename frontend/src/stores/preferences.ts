import { ref } from 'vue'

import { defineStore } from 'pinia'

import { getApiToken, getAuthToken, getUserId, http } from '@/api/http'

export type ThemePreference = 'light' | 'dark' | 'system'
export type ThinkingPreference = 'fast' | 'deep' | 'auto'
export type SendKeyPreference = 'enter' | 'ctrl_enter'
export type DefaultPagePreference = 'chat' | 'dashboard' | 'tasks' | 'automation' | 'skills'
export type TableDensityPreference = 'comfortable' | 'compact'

export interface DashboardViewPreference {
  days?: number
  custom?: boolean
  custom_range?: [string, string] | null
  metrics?: string[]
}

export interface UserPreferences {
  theme?: ThemePreference
  thinking_mode?: ThinkingPreference
  send_key?: SendKeyPreference
  auto_scroll?: boolean
  reasoning_expanded?: boolean
  default_page?: DefaultPagePreference
  table_page_size?: number
  table_density?: TableDensityPreference
  reduced_motion?: boolean
  show_trace_rows?: boolean
  sider_collapsed?: boolean
  onboarding_seen?: boolean
  dashboard_view?: DashboardViewPreference
  known_auto_skills?: string[]
  notified_task_failures?: string[]
}

/** 旧版存在 localStorage 的偏好键：首次加载时迁移进数据库并从本地删除 */
const LEGACY_KEYS: Record<keyof UserPreferences, string> = {
  theme: 'ad-agent:theme',
  thinking_mode: 'ad-agent:thinking-mode',
  send_key: '',
  auto_scroll: '',
  reasoning_expanded: '',
  default_page: '',
  table_page_size: '',
  table_density: '',
  reduced_motion: '',
  show_trace_rows: '',
  sider_collapsed: 'ad-agent:sider-collapsed',
  onboarding_seen: '',
  dashboard_view: 'ad-agent:dashboard-view',
  known_auto_skills: 'ad-agent:known-auto-skills',
  notified_task_failures: 'ad-agent:notified-task-failures',
}

function readJson(raw: string | null): unknown {
  if (!raw) return undefined
  try {
    return JSON.parse(raw)
  } catch {
    return undefined
  }
}

function readLegacyPreferences(): UserPreferences {
  const prefs: UserPreferences = {}
  try {
    const theme = window.localStorage.getItem(LEGACY_KEYS.theme)
    if (theme === 'light' || theme === 'dark' || theme === 'system') prefs.theme = theme
    const thinking = window.localStorage.getItem(LEGACY_KEYS.thinking_mode)
    if (thinking === 'fast' || thinking === 'deep' || thinking === 'auto') {
      prefs.thinking_mode = thinking
    }
    const collapsed = window.localStorage.getItem(LEGACY_KEYS.sider_collapsed)
    if (collapsed === '1' || collapsed === '0') prefs.sider_collapsed = collapsed === '1'
    const view = readJson(window.localStorage.getItem(LEGACY_KEYS.dashboard_view))
    if (view && typeof view === 'object' && !Array.isArray(view)) {
      const raw = view as Record<string, unknown>
      const cleaned: DashboardViewPreference = {}
      if (typeof raw.days === 'number' && raw.days >= 1 && raw.days <= 370) cleaned.days = raw.days
      if (typeof raw.custom === 'boolean') cleaned.custom = raw.custom
      if (
        Array.isArray(raw.customRange) &&
        raw.customRange.length === 2 &&
        raw.customRange.every((item) => typeof item === 'string')
      ) {
        cleaned.custom_range = [String(raw.customRange[0]), String(raw.customRange[1])]
      } else if (
        Array.isArray(raw.custom_range) &&
        raw.custom_range.length === 2 &&
        raw.custom_range.every((item) => typeof item === 'string')
      ) {
        cleaned.custom_range = [String(raw.custom_range[0]), String(raw.custom_range[1])]
      }
      if (Array.isArray(raw.metrics)) {
        cleaned.metrics = raw.metrics.filter((item): item is string => typeof item === 'string')
      }
      prefs.dashboard_view = cleaned
    }
    const knownSkills = readJson(window.localStorage.getItem(LEGACY_KEYS.known_auto_skills))
    if (Array.isArray(knownSkills)) {
      prefs.known_auto_skills = knownSkills.filter(
        (item): item is string => typeof item === 'string',
      )
    }
    const notified = readJson(window.localStorage.getItem(LEGACY_KEYS.notified_task_failures))
    if (Array.isArray(notified)) {
      prefs.notified_task_failures = notified.filter(
        (item): item is string => typeof item === 'string',
      )
    }
  } catch {
    /* localStorage 不可用时按无旧偏好处理 */
  }
  return prefs
}

function clearLegacyPreferences(): void {
  try {
    for (const [key, storageKey] of Object.entries(LEGACY_KEYS)) {
      // 主题保留一份本地镜像给 index.html 首屏预涂，避免刷新闪白/闪亮
      if (key === 'theme' || !storageKey) continue
      window.localStorage.removeItem(storageKey)
    }
  } catch {
    /* localStorage 不可用时忽略 */
  }
}

/** 只挑出数据库里还没有的旧偏好字段，避免覆盖用户在新版本改过的值 */
function pickMissingLegacy(legacy: UserPreferences, remote: UserPreferences): UserPreferences {
  const missing: UserPreferences = {}
  if (legacy.theme !== undefined && remote.theme === undefined) missing.theme = legacy.theme
  if (legacy.thinking_mode !== undefined && remote.thinking_mode === undefined) {
    missing.thinking_mode = legacy.thinking_mode
  }
  if (legacy.sider_collapsed !== undefined && remote.sider_collapsed === undefined) {
    missing.sider_collapsed = legacy.sider_collapsed
  }
  if (legacy.dashboard_view !== undefined && remote.dashboard_view === undefined) {
    missing.dashboard_view = legacy.dashboard_view
  }
  if (legacy.known_auto_skills !== undefined && remote.known_auto_skills === undefined) {
    missing.known_auto_skills = legacy.known_auto_skills
  }
  if (legacy.notified_task_failures !== undefined && remote.notified_task_failures === undefined) {
    missing.notified_task_failures = legacy.notified_task_failures
  }
  return missing
}

function mergePreferences(base: UserPreferences, patch: UserPreferences): UserPreferences {
  return {
    ...base,
    ...patch,
    dashboard_view:
      patch.dashboard_view !== undefined ? patch.dashboard_view : base.dashboard_view,
  }
}

/**
 * 用户偏好与提醒去重状态：数据库按账号保存，换浏览器/清缓存不丢。
 * 加载前先用旧 localStorage 值兜底，加载后若数据库为空则把旧偏好迁移上去。
 */
export const usePreferencesStore = defineStore('preferences', () => {
  const prefs = ref<UserPreferences>({})
  const loaded = ref(false)
  let loadingPromise: Promise<void> | null = null
  let saveTimer: number | undefined
  let pendingPatch: UserPreferences = {}
  let loadedOwner = ''

  function applyLocal(patch: UserPreferences): void {
    prefs.value = mergePreferences(prefs.value, patch)
  }

  function flushSave(keepalive = false): void {
    saveTimer = undefined
    const patch = pendingPatch
    pendingPatch = {}
    const keys = Object.keys(patch)
    if (!keys.length) return
    if (keepalive && typeof window !== 'undefined' && typeof window.fetch === 'function') {
      // 关标签页/切后台时用 fetch keepalive 把最后一次改动送达，避免 260ms 防抖窗口内丢失
      const base = String(http.defaults.baseURL || '/api').replace(/\/$/, '')
      const headers: Record<string, string> = { 'Content-Type': 'application/json' }
      const authToken = getAuthToken()
      if (authToken) headers['X-Auth-Token'] = authToken
      const apiToken = getApiToken()
      if (apiToken) headers.Authorization = `Bearer ${apiToken}`
      const userId = getUserId()
      if (userId) headers['X-User-Id'] = userId
      try {
        void window
          .fetch(`${base}/auth/preferences`, {
            method: 'PATCH',
            credentials: 'include',
            keepalive: true,
            headers,
            body: JSON.stringify(patch),
          })
          .catch(() => undefined)
        return
      } catch {
        /* 发送失败时继续走下面的常规请求兜底 */
      }
    }
    // 失败时把本次改动合并回待提交队列（更新的改动优先），下次偏好变更或页面隐藏时重试
    void http.patch('/auth/preferences', patch).catch(() => {
      pendingPatch = mergePreferences(patch, pendingPatch)
    })
  }

  function set(patch: UserPreferences): void {
    applyLocal(patch)
    pendingPatch = mergePreferences(pendingPatch, patch)
    if (typeof window === 'undefined') return
    window.clearTimeout(saveTimer)
    saveTimer = window.setTimeout(flushSave, 260)
  }

  // 页面隐藏或关闭前立刻落库最后未发送的偏好（正常停留在页面内仍走 260ms 防抖）
  if (typeof window !== 'undefined') {
    window.addEventListener('pagehide', () => flushSave(true))
    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden') flushSave(true)
      })
    }
  }

  async function load(force = false): Promise<void> {
    if (loaded.value && !force) return
    if (loadingPromise) return loadingPromise
    loadingPromise = (async () => {
      const legacy = readLegacyPreferences()
      // 先用本地旧值填充，接口回来后再覆盖，避免首屏偏好闪烁
      if (!loaded.value && Object.keys(legacy).length) prefs.value = legacy
      try {
        const { data } = await http.get<{ preferences?: UserPreferences }>('/auth/preferences')
        const remote =
          data && typeof data.preferences === 'object' && data.preferences
            ? (data.preferences as UserPreferences)
            : {}
        // 取走接口等待期间用户刚改的偏好，稍后合并并补发，避免被接口返回覆盖
        const queued = pendingPatch
        pendingPatch = {}
        const legacyMissing = pickMissingLegacy(legacy, remote)
        let mergedRemote: UserPreferences = mergePreferences(remote, legacyMissing)
        let migrated = true
        if (Object.keys(legacyMissing).length) {
          try {
            // 迁移必须等数据库确认成功后再删旧键，否则网络抖动会直接丢偏好
            const saved = await http.patch<{ preferences?: UserPreferences }>(
              '/auth/preferences',
              legacyMissing,
            )
            if (saved.data && typeof saved.data.preferences === 'object' && saved.data.preferences) {
              mergedRemote = saved.data.preferences
            }
          } catch {
            migrated = false
          }
        }
        prefs.value = mergePreferences(mergedRemote, queued)
        if (Object.keys(queued).length) {
          // 加载期间改过的值合并后补发一次
          pendingPatch = mergePreferences(pendingPatch, queued)
          flushSave()
        }
        if (migrated) {
          clearLegacyPreferences()
          loaded.value = true
        }
      } catch {
        // 接口不可用时保留本地旧值兜底，loaded 保持 false，下次路由切换会重试
        if (!loaded.value) prefs.value = mergePreferences(legacy, pendingPatch)
      } finally {
        loadingPromise = null
      }
    })()
    return loadingPromise
  }

  /** 切换账号时清空内存状态，保证重新从数据库加载新账号偏好 */
  function reset(owner = ''): void {
    // 同一账号重复调用（例如路由切换重试上次失败的加载）不清空内存态，避免丢掉未提交改动
    if (owner && owner === loadedOwner) return
    loadedOwner = owner
    if (saveTimer !== undefined) {
      window.clearTimeout(saveTimer)
      saveTimer = undefined
    }
    pendingPatch = {}
    prefs.value = {}
    loaded.value = false
    loadingPromise = null
  }

  return { prefs, loaded, load, set, reset }
})