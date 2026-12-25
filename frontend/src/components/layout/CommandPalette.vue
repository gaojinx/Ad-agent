<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch, type Component } from 'vue'

import {
  AlarmClock,
  ChatDotRound,
  Coin,
  DataAnalysis,
  Delete,
  Document,
  DocumentChecked,
  Lock,
  MagicStick,
  Monitor,
  Moon,
  Plus,
  Reading,
  Search,
  Setting,
  Sunny,
  User,
} from '@element-plus/icons-vue'
import { useRoute, useRouter } from 'vue-router'

import { searchGlobal, searchSessions } from '@/api/chat'
import type { GlobalSearchItem } from '@/api/chat'
import type { SessionSearchItem } from '@/api/types'
import { useAuthStore } from '@/stores/auth'
import { useChatStore } from '@/stores/chat'
import { useThemeStore } from '@/stores/theme'

interface PaletteItem {
  id: string
  kind: 'page' | 'action' | 'session' | 'object'
  label: string
  description?: string
  meta?: string
  keywords?: string
  icon: Component
  path?: string
  sessionId?: string
  sessionTitle?: string
  /** 全局对象类型（M12）：task / knowledge / plan */
  objectType?: string
  action?: () => void | Promise<void>
}

interface RecentObject {
  id: string
  label: string
  description: string
  path: string
  objectType: string
}

interface PaletteGroup {
  key: string
  title: string
  items: PaletteItem[]
}

const router = useRouter()
const route = useRoute()
const authStore = useAuthStore()
const chatStore = useChatStore()
const themeStore = useThemeStore()

const visible = ref(false)
const query = ref('')
const activeIndex = ref(0)
const inputRef = ref<{ focus: () => void } | null>(null)

const sessionResults = ref<SessionSearchItem[]>([])
const objectResults = ref<GlobalSearchItem[]>([])
const searchedQuery = ref('')
const searchLoading = ref(false)
const searchError = ref('')
let searchTimer: number | undefined
let searchSeq = 0

/* 最近访问对象（M12）：本地保存，空搜索时快捷回到最近查看的任务 / 计划等 */
const RECENT_OBJECTS_KEY = 'ad-agent:recent-objects'
const recentObjects = ref<RecentObject[]>([])

function loadRecentObjects(): void {
  try {
    const raw = window.localStorage.getItem(RECENT_OBJECTS_KEY)
    const parsed = raw ? JSON.parse(raw) : []
    if (!Array.isArray(parsed)) return
    const rawItems = parsed as RecentObject[]
    const validItems = rawItems.filter(
      (item) =>
        item &&
        typeof item.path === 'string' &&
        item.label &&
        router.resolve(item.path).matched.length > 0,
    )
    // 历史记录可能指向已下线页面，读取时顺手清掉失效项，避免留下死链接
    if (validItems.length !== rawItems.length) {
      try {
        window.localStorage.setItem(RECENT_OBJECTS_KEY, JSON.stringify(validItems))
      } catch {
        /* 存储不可用时忽略，仅内存过滤 */
      }
    }
    recentObjects.value = validItems.slice(0, 8)
  } catch {
    recentObjects.value = []
  }
}

function rememberRecentObject(item: PaletteItem): void {
  if (!item.path) return
  const entry: RecentObject = {
    id: item.id,
    label: item.label,
    description: item.description || '',
    path: item.path,
    objectType: item.objectType || 'object',
  }
  const next = [entry, ...recentObjects.value.filter((old) => old.path !== entry.path)].slice(0, 8)
  recentObjects.value = next
  try {
    window.localStorage.setItem(RECENT_OBJECTS_KEY, JSON.stringify(next))
  } catch {
    /* 存储不可用时仅本次会话生效 */
  }
}

const OBJECT_ICONS: Record<string, Component> = {
  task: AlarmClock,
  knowledge: Document,
  plan: DataAnalysis,
}

const OBJECT_LABELS: Record<string, string> = {
  task: '定时任务',
  knowledge: '知识',
  plan: '计划',
}

const recentObjectItems = computed<PaletteItem[]>(() =>
  recentObjects.value.map((item) => ({
    id: `recent-${item.id}`,
    kind: 'object' as const,
    label: item.label,
    description: item.description,
    meta: `最近访问 · ${OBJECT_LABELS[item.objectType] || '对象'}`,
    icon: OBJECT_ICONS[item.objectType] || Search,
    path: item.path,
    objectType: item.objectType,
  })),
)

const objectItems = computed<PaletteItem[]>(() => {
  const q = normalize(query.value)
  if (!q || searchedQuery.value !== q) return []
  return objectResults.value.map((item) => ({
    id: `object-${item.type}-${item.id}`,
    kind: 'object' as const,
    label: item.title,
    description: item.subtitle,
    meta: `${OBJECT_LABELS[item.type] || '对象'}${item.meta ? ` · ${item.meta}` : ''}`,
    icon: OBJECT_ICONS[item.type] || Search,
    path: item.route,
    objectType: item.type,
  }))
})

const adminAccess = computed(() => authStore.isAdmin || !authStore.authEnabled)
const superAdminAccess = computed(() => authStore.isSuperAdmin || !authStore.authEnabled)

const pageItems = computed<PaletteItem[]>(() => {
  const items: PaletteItem[] = [
    {
      id: 'page-chat',
      kind: 'page',
      label: '智能问数',
      description: '用自然语言查询投放数据、分析异常',
      keywords: 'chat 对话 问数 ai sql',
      icon: ChatDotRound,
      path: '/chat',
    },
    {
      id: 'page-dashboard',
      kind: 'page',
      label: '数据看板',
      description: '核心指标、趋势图与计划排行',
      keywords: 'dashboard 看板 指标 趋势 排行',
      icon: DataAnalysis,
      path: '/dashboard',
    },
    {
      id: 'page-tasks',
      kind: 'page',
      label: '定时任务',
      description: '每日/每周自动生成报告与数据同步',
      keywords: 'tasks 定时 任务 同步 补数',
      icon: AlarmClock,
      path: '/tasks',
    },
    {
      id: 'page-skills',
      kind: 'page',
      label: '技能',
      description: '沉淀可复用的分析口径与技能',
      keywords: 'skills 技能 口径 模板',
      icon: MagicStick,
      path: '/skills',
    },
    {
      id: 'page-manual',
      kind: 'page',
      label: '使用手册',
      description: '图文操作说明与常见问题',
      keywords: 'manual help 帮助 文档 手册',
      icon: Reading,
      path: '/manual',
    },
    {
      id: 'page-settings-personal',
      kind: 'page',
      label: '个人设置',
      description: '外观主题、账号安全与积分',
      keywords: 'settings 设置 个人 账号 密码 积分',
      icon: Setting,
      path: '/settings/personal',
    },
    {
      id: 'page-settings-general',
      kind: 'page',
      label: '个人设置 · 通用设置',
      description: '发送快捷键、自动滚动与思考过程展开',
      keywords: 'general 通用 快捷键 发送 滚动 思考过程 偏好',
      icon: Setting,
      path: '/settings/personal?tab=general',
    },
    {
      id: 'page-settings-appearance',
      kind: 'page',
      label: '个人设置 · 外观主题',
      description: '切换亮色 / 暗色 / 跟随系统',
      keywords: 'appearance 外观 主题 暗色 亮色',
      icon: Moon,
      path: '/settings/personal?tab=appearance',
    },
    {
      id: 'page-settings-account',
      kind: 'page',
      label: '个人设置 · 账号与积分',
      description: '积分余额、修改密码与登录安全',
      keywords: 'account 账号 密码 积分 安全',
      icon: Lock,
      path: '/settings/personal?tab=account',
    },
  ]
  if (adminAccess.value) {
    items.push(
      {
        id: 'page-eval',
        kind: 'page',
        label: '评估报告',
        description: '查看问数评估通过率与失败用例',
        keywords: 'eval 评估 报告 测试 准确率',
        icon: DocumentChecked,
        path: '/eval',
      },
      {
        id: 'page-knowledge',
        kind: 'page',
        label: '知识库',
        description: '管理业务口径与待审核知识',
        keywords: 'knowledge 知识库 口径 审核',
        icon: Document,
        path: '/knowledge',
      },
      {
        id: 'page-trash',
        kind: 'page',
        label: '回收站',
        description: '恢复或彻底删除已移除的会话与任务',
        keywords: 'trash 回收站 删除 恢复',
        icon: Delete,
        path: '/trash',
      },
      {
        id: 'page-settings-conversations',
        kind: 'page',
        label: '对话与反馈',
        description: '全部会话、回答反馈与操作审计',
        keywords: 'conversations feedback audit 对话 反馈 审计',
        icon: ChatDotRound,
        path: '/settings/conversations',
      },
    )
  }
  if (superAdminAccess.value) {
    items.push(
      {
        id: 'page-settings-ai-data',
        kind: 'page',
        label: 'AI 与数据',
        description: 'AI 模型、数据源、数据管理',
        keywords: 'settings ai data 模型 数据源 数据管理',
        icon: Monitor,
        path: '/settings/ai-data',
      },
      {
        id: 'page-settings-model',
        kind: 'page',
        label: 'AI 与数据 · 模型配置',
        description: '模型接口、API Key、回答模式',
        keywords: 'model llm api key 模型 配置 温度',
        icon: MagicStick,
        path: '/settings/ai-data?tab=model',
      },
      {
        id: 'page-settings-datasource',
        kind: 'page',
        label: 'AI 与数据 · 数据源',
        description: '巨量同步、外部数据源与数据健康',
        keywords: 'datasource source 数据源 同步 巨量 健康',
        icon: DataAnalysis,
        path: '/settings/ai-data?tab=datasource',
      },
      {
        id: 'page-settings-data',
        kind: 'page',
        label: 'AI 与数据 · 数据管理',
        description: '导入表格、附件临时表与模拟数据',
        keywords: 'data import 数据管理 导入 附件 临时表',
        icon: Document,
        path: '/settings/ai-data?tab=data',
      },
      {
        id: 'page-settings-users',
        kind: 'page',
        label: '用户与积分',
        description: '新建用户、角色分配与月度积分报表',
        keywords: 'users credits 用户 积分 账号 权限 管理',
        icon: User,
        path: '/settings/users',
      },
      {
        id: 'page-settings-credits',
        kind: 'page',
        label: '月度积分报表',
        description: '按账号查看积分发放与消耗',
        keywords: 'credits report 积分 报表 月度',
        icon: Coin,
        path: '/settings/users?tab=credits',
      },
    )
  }
  return items
})

const actionItems = computed<PaletteItem[]>(() => [
  {
    id: 'action-new-chat',
    kind: 'action',
    label: '新建对话',
    description: '开始一个新的分析对话',
    keywords: 'new chat 新建 对话 会话',
    icon: Plus,
    action: async () => {
      chatStore.newConversation()
      if (route.path !== '/chat') await router.push('/chat')
    },
  },
  {
    id: 'action-task-center',
    kind: 'action',
    label: '打开任务中心',
    description: '查看运行中的任务、失败原因和最近报告',
    keywords: 'task center 任务中心 状态 失败 重试',
    icon: AlarmClock,
    action: () => {
      window.dispatchEvent(new CustomEvent('ad-agent:open-task-center'))
    },
  },
  {
    id: 'action-onboarding',
    kind: 'action',
    label: '重新查看新手引导',
    description: '回顾 4 步快速上手引导',
    keywords: 'tour onboarding 引导 教程 新手',
    icon: Reading,
    action: () => {
      window.dispatchEvent(new CustomEvent('ad-agent:start-onboarding'))
    },
  },
  {
    id: 'action-theme',
    kind: 'action',
    label: themeStore.resolved === 'dark' ? '切换到浅色主题' : '切换到深色主题',
    description: '切换界面外观',
    keywords: 'theme dark light 主题 外观 暗色 亮色',
    icon: themeStore.resolved === 'dark' ? Sunny : Moon,
    action: () => {
      themeStore.setMode(themeStore.resolved === 'dark' ? 'light' : 'dark')
    },
  },
  {
    id: 'action-manual',
    kind: 'action',
    label: '打开系统使用手册',
    description: '图文操作说明与常见问题',
    keywords: 'manual help 手册 帮助 文档',
    icon: Reading,
    action: async () => {
      if (route.path !== '/manual') await router.push('/manual')
    },
  },
])

function normalize(value: string): string {
  return value.trim().toLowerCase()
}

function matchesTokens(item: PaletteItem, tokens: string[]): boolean {
  const haystack = `${item.label} ${item.description || ''} ${item.keywords || ''}`.toLowerCase()
  return tokens.every((token) => haystack.includes(token))
}

/** 搜索结果排序：标题直接命中的排在只有关键词/描述命中的前面 */
function scoreItem(item: PaletteItem, q: string): number {
  const label = item.label.toLowerCase()
  const description = (item.description || '').toLowerCase()
  if (label === q) return 100
  if (label.startsWith(q)) return 70
  if (label.includes(q)) return 50
  let score = 0
  if (description.includes(q)) score += 20
  if ((item.keywords || '').toLowerCase().includes(q)) score += 10
  return score
}

function filterRanked(items: PaletteItem[], tokens: string[], q: string): PaletteItem[] {
  return items
    .filter((item) => matchesTokens(item, tokens))
    .map((item, index) => ({ item, index, score: scoreItem(item, q) }))
    .sort((a, b) => b.score - a.score || a.index - b.index)
    .map((entry) => entry.item)
}

function shorten(value: string, max = 64): string {
  const clean = String(value || '').replace(/\s+/g, ' ').trim()
  return clean.length > max ? `${clean.slice(0, max)}…` : clean
}

const localSessionItems = computed<PaletteItem[]>(() => {
  const q = normalize(query.value)
  const tokens = q ? q.split(/\s+/) : []
  const items: PaletteItem[] = []
  for (const conv of chatStore.sortedConversations) {
    if (!q && conv.messages.length === 0 && (!conv.title || conv.title === '新对话')) continue
    if (q) {
      const title = (conv.title || '').toLowerCase()
      const hit = tokens.every((token) => title.includes(token)) ||
        conv.messages.some((msg) => {
          const text = `${msg.text || ''} ${msg.question || ''}`.toLowerCase()
          return tokens.every((token) => text.includes(token))
        })
      if (!hit) continue
    }
    const lastQuestion = [...conv.messages].reverse().find((msg) => msg.role === 'user')
    items.push({
      id: `session-local-${conv.id}`,
      kind: 'session',
      label: conv.title || '新对话',
      description: shorten(lastQuestion?.text || lastQuestion?.question || `${conv.messages.length} 条消息`),
      meta: q ? '本地最近' : '',
      icon: ChatDotRound,
      sessionId: conv.id,
      sessionTitle: conv.title,
    })
    if (items.length >= (q ? 6 : 5)) break
  }
  return items
})

const serverSessionItems = computed<PaletteItem[]>(() => {
  const q = normalize(query.value)
  if (!q || searchedQuery.value !== q) return []
  const items: PaletteItem[] = []
  for (const hit of sessionResults.value) {
    if (!hit.session_id) continue
    items.push({
      id: `session-server-${hit.session_id}-${hit.seq}`,
      kind: 'session',
      label: hit.title || '未命名对话',
      description: shorten(hit.question || hit.answer || '匹配的对话记录'),
      meta: hit.seq ? `第 ${hit.seq} 轮` : '',
      icon: ChatDotRound,
      sessionId: hit.session_id,
      sessionTitle: hit.title,
    })
  }
  return items
})

const sessionItems = computed<PaletteItem[]>(() => {
  const q = normalize(query.value)
  if (!q) return localSessionItems.value
  const merged: PaletteItem[] = []
  const seen = new Set<string>()
  for (const item of [...serverSessionItems.value, ...localSessionItems.value]) {
    const key = item.sessionId || item.id
    if (seen.has(key)) continue
    seen.add(key)
    merged.push(item)
    if (merged.length >= 8) break
  }
  return merged
})

const sessionLoading = computed(() => {
  const q = normalize(query.value)
  return Boolean(q) && (searchLoading.value || (!searchError.value && searchedQuery.value !== q && sessionItems.value.length === 0))
})

const groups = computed<PaletteGroup[]>(() => {
  const q = normalize(query.value)
  if (!q) {
    const result: PaletteGroup[] = [
      { key: 'actions', title: '快捷操作', items: actionItems.value },
      { key: 'pages', title: '页面与设置', items: pageItems.value },
    ]
    if (recentObjectItems.value.length) {
      result.push({ key: 'recent-objects', title: '最近访问', items: recentObjectItems.value })
    }
    if (localSessionItems.value.length) {
      result.push({ key: 'sessions', title: '最近对话', items: localSessionItems.value })
    }
    return result
  }
  const tokens = q.split(/\s+/)
  const actions = filterRanked(actionItems.value, tokens, q)
  const pages = filterRanked(pageItems.value, tokens, q)
  const result: PaletteGroup[] = []
  if (actions.length || pages.length) {
    result.push({ key: 'results', title: '页面与功能', items: [...actions, ...pages] })
  }
  if (objectItems.value.length) {
    result.push({ key: 'objects', title: '业务对象', items: objectItems.value })
  }
  result.push({ key: 'sessions', title: '对话记录', items: sessionItems.value })
  return result
})

const flatItems = computed(() => groups.value.flatMap((group) => group.items))

function flatIndex(item: PaletteItem): number {
  return flatItems.value.findIndex((entry) => entry.id === item.id)
}

watch(query, (value) => {
  activeIndex.value = 0
  if (searchTimer) window.clearTimeout(searchTimer)
  searchSeq += 1
  const seq = searchSeq
  const q = normalize(value)
  searchError.value = ''
  if (!q) {
    sessionResults.value = []
    objectResults.value = []
    searchedQuery.value = ''
    searchLoading.value = false
    return
  }
  const timer = window.setTimeout(() => {
    void runSearch(q, seq)
  }, 260)
  searchTimer = timer
})

watch(flatItems, (items) => {
  if (activeIndex.value >= items.length) activeIndex.value = 0
})

async function runSearch(q: string, seq: number): Promise<void> {
  searchLoading.value = true
  try {
    const [response, objects] = await Promise.all([
      searchSessions(q, 8),
      searchGlobal(q, 5),
    ])
    if (seq !== searchSeq) return
    sessionResults.value = response.items
    objectResults.value = objects
    searchedQuery.value = q
    searchError.value = ''
  } catch {
    if (seq !== searchSeq) return
    sessionResults.value = []
    objectResults.value = []
    searchedQuery.value = q
    searchError.value = '搜索失败'
  } finally {
    if (seq === searchSeq) searchLoading.value = false
  }
}

function retrySearch(): void {
  if (searchTimer) window.clearTimeout(searchTimer)
  const q = normalize(query.value)
  if (!q) return
  searchSeq += 1
  searchError.value = ''
  void runSearch(q, searchSeq)
}

function openPalette(): void {
  if (visible.value) return
  visible.value = true
}

function closePalette(): void {
  visible.value = false
}

function togglePalette(): void {
  if (visible.value) closePalette()
  else openPalette()
}

watch(visible, (open) => {
  if (open) {
    query.value = ''
    sessionResults.value = []
    objectResults.value = []
    searchedQuery.value = ''
    searchError.value = ''
    searchLoading.value = false
    activeIndex.value = 0
    searchSeq += 1
    loadRecentObjects()
    return
  }
  if (searchTimer) window.clearTimeout(searchTimer)
  searchSeq += 1
  searchLoading.value = false
})

watch(
  () => route.fullPath,
  () => {
    if (visible.value) closePalette()
  },
)

function focusInput(): void {
  void nextTick(() => inputRef.value?.focus())
}

function scrollActiveIntoView(): void {
  void nextTick(() => {
    document.querySelector('.command-palette .palette-item.active')?.scrollIntoView({ block: 'nearest' })
  })
}

function moveActive(delta: number): void {
  const items = flatItems.value
  if (!items.length) return
  activeIndex.value = (activeIndex.value + delta + items.length) % items.length
  scrollActiveIntoView()
}

async function runItem(item: PaletteItem | undefined): Promise<void> {
  if (!item) return
  closePalette()
  if (item.kind === 'session' && item.sessionId) {
    void chatStore.openConversation(item.sessionId, item.sessionTitle)
    if (route.path !== '/chat') await router.push('/chat')
    return
  }
  if (item.action) {
    await item.action()
    return
  }
  if (item.path) {
    if (item.kind === 'object') rememberRecentObject(item)
    if (route.fullPath !== item.path) await router.push(item.path)
  }
}

function onInputKeydown(event: KeyboardEvent): void {
  if (event.key === 'ArrowDown') {
    event.preventDefault()
    moveActive(1)
    return
  }
  if (event.key === 'ArrowUp') {
    event.preventDefault()
    moveActive(-1)
    return
  }
  if (event.key === 'Escape') {
    event.preventDefault()
    closePalette()
    return
  }
  if (event.key === 'Enter') {
    event.preventDefault()
    if (!flatItems.value.length && searchError.value && normalize(query.value)) {
      retrySearch()
      return
    }
    const target = flatItems.value[activeIndex.value]
    if (target) void runItem(target)
  }
}

function onGlobalKeydown(event: KeyboardEvent): void {
  if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    togglePalette()
  }
}

function onOpenCommandEvent(): void {
  openPalette()
}

onMounted(() => {
  window.addEventListener('keydown', onGlobalKeydown)
  window.addEventListener('ad-agent:open-command', onOpenCommandEvent)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onGlobalKeydown)
  window.removeEventListener('ad-agent:open-command', onOpenCommandEvent)
  if (searchTimer) window.clearTimeout(searchTimer)
})
</script>

<template>
  <el-dialog
    v-model="visible"
    class="command-dialog"
    width="640px"
    top="11vh"
    :show-close="false"
    :close-on-click-modal="true"
    append-to-body
    @opened="focusInput"
  >
    <div class="command-palette" role="dialog" aria-label="全局搜索">
      <div class="palette-search">
        <el-input
          ref="inputRef"
          v-model="query"
          size="large"
          clearable
          placeholder="搜索页面、设置或对话记录…"
          aria-label="搜索页面、设置或对话记录"
          @keydown="onInputKeydown"
        >
          <template #prefix>
            <el-icon :size="17"><Search /></el-icon>
          </template>
          <template #suffix>
            <kbd class="palette-esc">Esc</kbd>
          </template>
        </el-input>
      </div>

      <div class="palette-results" role="listbox" aria-label="搜索结果">
        <section v-for="group in groups" :key="group.key" class="palette-group">
          <div class="palette-group-head">
            <span>{{ group.title }}</span>
            <span v-if="group.key === 'sessions' && query.trim() && sessionLoading" class="palette-searching">
              <i class="palette-spinner" aria-hidden="true" />正在搜索全部对话…
            </span>
          </div>

          <template v-if="group.items.length">
            <button
              v-for="item in group.items"
              :key="item.id"
              type="button"
              role="option"
              class="palette-item"
              :class="{ active: flatIndex(item) === activeIndex }"
              :aria-selected="flatIndex(item) === activeIndex"
              @mouseenter="activeIndex = flatIndex(item)"
              @click="runItem(item)"
            >
              <span class="palette-item-icon">
                <el-icon :size="16"><component :is="item.icon" /></el-icon>
              </span>
              <span class="palette-item-body">
                <span class="palette-item-label">{{ item.label }}</span>
                <span v-if="item.description" class="palette-item-desc">{{ item.description }}</span>
              </span>
              <span v-if="item.meta" class="palette-item-meta">{{ item.meta }}</span>
              <span class="palette-item-kind">
                {{ item.kind === 'action' ? '操作' : item.kind === 'session' ? '对话' : '页面' }}
              </span>
            </button>
          </template>

          <div v-else-if="group.key === 'sessions' && query.trim()" class="palette-empty">
            <template v-if="sessionLoading">
              <i class="palette-spinner" aria-hidden="true" /> 正在搜索对话…
            </template>
            <template v-else-if="searchError">
              <span class="palette-error-text">{{ searchError }}，仅显示本地最近对话</span>
              <button type="button" class="palette-retry" @click="retrySearch">重试</button>
            </template>
            <template v-else>没有找到匹配的对话</template>
          </div>

          <div v-else-if="group.key === 'results' && !group.items.length" class="palette-empty">
            没有匹配的页面或功能
          </div>
        </section>
      </div>

      <footer class="palette-footer">
        <span class="palette-hints">
          <span class="palette-hint"><kbd>↑</kbd><kbd>↓</kbd> 选择</span>
          <span class="palette-hint"><kbd>Enter</kbd> 打开</span>
          <span class="palette-hint"><kbd>Esc</kbd> 关闭</span>
        </span>
        <span class="palette-brand-hint">Ad Agent · 全局搜索</span>
      </footer>
    </div>
  </el-dialog>
</template>

<style scoped>
.command-palette {
  display: flex;
  flex-direction: column;
  min-height: 0;
  color: var(--text);
}

.palette-search {
  padding: 12px 14px;
  border-bottom: 1px solid var(--border);
}

.palette-search :deep(.el-input__wrapper) {
  padding: 2px 6px;
  background: transparent;
  box-shadow: none !important;
  font-size: 15px;
}

.palette-search :deep(.el-input__inner) {
  height: 34px;
  font-size: 15px;
}

.palette-esc,
.palette-hint kbd {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 20px;
  height: 20px;
  padding: 0 5px;
  border: 1px solid var(--border);
  border-radius: 5px;
  background: var(--app-bg);
  color: var(--muted);
  font-family: inherit;
  font-size: 10.5px;
  line-height: 1;
}

.palette-results {
  max-height: min(54vh, 460px);
  overflow-y: auto;
  padding: 6px 8px 8px;
}

.palette-group + .palette-group {
  margin-top: 4px;
}

.palette-group-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 8px 5px;
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 600;
  letter-spacing: 0.03em;
}

.palette-searching {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-weight: 400;
}

.palette-spinner {
  display: inline-block;
  width: 10px;
  height: 10px;
  border: 1.5px solid currentColor;
  border-top-color: transparent;
  border-radius: 50%;
  animation: palette-spin 0.8s linear infinite;
}

.palette-item {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 8px 9px;
  border: none;
  border-radius: 9px;
  background: transparent;
  color: var(--text);
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.palette-item.active {
  background: color-mix(in srgb, var(--brand) 11%, transparent);
}

.palette-item-icon {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--app-bg);
  color: var(--muted);
}

.palette-item.active .palette-item-icon {
  border-color: color-mix(in srgb, var(--brand) 34%, var(--border));
  color: var(--brand);
}

.palette-item-body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.palette-item-label {
  overflow: hidden;
  font-size: 13.5px;
  font-weight: 550;
  line-height: 1.4;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.palette-item-desc {
  overflow: hidden;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.4;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.palette-item-meta {
  flex: none;
  max-width: 120px;
  overflow: hidden;
  color: var(--muted);
  font-size: 11px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.palette-item-kind {
  flex: none;
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--app-bg);
  color: var(--muted);
  font-size: 10.5px;
  line-height: 1.6;
}

.palette-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 20px 12px;
  color: var(--muted);
  font-size: 12.5px;
  text-align: center;
}

.palette-error-text {
  color: var(--warning);
}

.palette-retry {
  padding: 2px 8px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--app-bg);
  color: var(--brand);
  font: inherit;
  cursor: pointer;
}

.palette-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 14px;
  border-top: 1px solid var(--border);
  background: color-mix(in srgb, var(--panel) 76%, var(--app-bg));
  color: var(--muted);
  font-size: 11px;
}

.palette-hints {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.palette-hint {
  display: inline-flex;
  align-items: center;
  gap: 3px;
}

.palette-brand-hint {
  white-space: nowrap;
}

@keyframes palette-spin {
  to {
    transform: rotate(360deg);
  }
}

@media (prefers-reduced-motion: reduce) {
  .palette-spinner {
    animation: none;
  }
}

@media (max-width: 560px) {
  .palette-results {
    max-height: 56vh;
  }

  .palette-item-kind {
    display: none;
  }

  .palette-brand-hint {
    display: none;
  }
}
</style>