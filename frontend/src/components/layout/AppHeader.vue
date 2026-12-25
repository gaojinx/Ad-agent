<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'

import { ArrowDown, Bell, Delete, Document, List, Lock, Menu, Monitor, Moon, Reading, Search, SwitchButton, Sunny, User, WarningFilled } from '@element-plus/icons-vue'

import { ElMessage, ElMessageBox } from 'element-plus'
import { useRouter } from 'vue-router'

import { getUsageSummary } from '@/api'
import { changePassword } from '@/api/auth'
import { ApiError } from '@/api/http'
import type { UsageSummary } from '@/api/types'
import RoleAvatar from '@/components/common/RoleAvatar.vue'
import BrandMark from '@/components/common/BrandMark.vue'
import TaskCenterDrawer from '@/components/layout/TaskCenterDrawer.vue'
import { useCapsuleIndicator } from '@/composables/useCapsuleIndicator'
import { useAuthStore } from '@/stores/auth'
import { useChatStore } from '@/stores/chat'
import { useHealthStore } from '@/stores/health'
import { useTasksStore } from '@/stores/tasks'
import { useThemeStore, type ThemeMode } from '@/stores/theme'
import { passwordPolicyError, passwordPolicyHint } from '@/utils/passwordPolicy'

defineProps<{ showPanel?: boolean }>()
const emit = defineEmits<{ (event: 'open-sider'): void; (event: 'open-panel'): void }>()
const router = useRouter()
const authStore = useAuthStore()
const healthStore = useHealthStore()
const chatStore = useChatStore()
const tasksStore = useTasksStore()
const themeStore = useThemeStore()
let timer: number | undefined
let taskTimer: number | undefined

/* 任务中心：顶栏徽标提示运行中与失败任务，打开时抽屉内每 5 秒刷新 */
const taskCenterOpen = ref(false)
const taskBadge = computed(
  () =>
    tasksStore.tasks.filter(
      (task) => task.last_status === 'running' || task.last_status === 'failed',
    ).length + (chatStore.loading ? 1 : 0),
)

function refreshTaskBadge(): void {
  void tasksStore.refreshQuiet()
}

function openCommandPalette(): void {
  window.dispatchEvent(new CustomEvent('ad-agent:open-command'))
}

function onOpenTaskCenterEvent(): void {
  taskCenterOpen.value = true
}

/* LLM 用量：顶栏胶囊展示今日 tokens，tooltip 给近 7 天趋势 */
const usage = ref<UsageSummary | null>(null)

async function loadUsage(): Promise<void> {
  try {
    usage.value = await getUsageSummary(7)
  } catch {
    usage.value = null // 用量不可见不影响顶栏其它状态
  }
}

function fmtTokens(value: number): string {
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}M`
  if (value >= 1_000) return `${Math.round(value / 1_000)}k`
  return String(value)
}

const usageScopeLabel = computed(() => {
  if (!authStore.authEnabled) return '系统'
  return authStore.isSuperAdmin ? '全站' : '我的'
})

const usageTooltip = computed(() => {
  if (!usage.value) return '用量统计不可用'
  const lines = usage.value.items
    .slice(0, 7)
    .map((item) => `${item.date.slice(5)}：${item.total_tokens.toLocaleString()} tokens`)
  return [
    `${usageScopeLabel.value}近 7 天 LLM 用量`,
    ...lines,
    `合计 ${usage.value.total_tokens.toLocaleString()} tokens · ${usage.value.requests} 次请求`,
  ].join('\n')
})

const themeOptions: { value: ThemeMode; label: string; icon: typeof Sunny }[] = [
  { value: 'dark', label: '暗色', icon: Moon },
  { value: 'light', label: '亮色', icon: Sunny },
  { value: 'system', label: '跟随系统', icon: Monitor },
]

function formatTime(ts: number): string {
  const date = new Date(ts)
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${pad(date.getHours())}:${pad(date.getMinutes())}`
}

function refreshHealth(): void {
  void healthStore.load()
  void loadUsage()
}

onMounted(() => {
  refreshHealth()
  refreshTaskBadge()
  window.addEventListener('ad-agent:settings-updated', refreshHealth)
  window.addEventListener('ad-agent:open-task-center', onOpenTaskCenterEvent)
  timer = window.setInterval(refreshHealth, 60_000)
  taskTimer = window.setInterval(refreshTaskBadge, 30_000)
  if (authStore.authEnabled && authStore.loggedIn) void authStore.refreshCredits()
})

onBeforeUnmount(() => {
  window.removeEventListener('ad-agent:settings-updated', refreshHealth)
  window.removeEventListener('ad-agent:open-task-center', onOpenTaskCenterEvent)
  if (timer) window.clearInterval(timer)
  if (taskTimer) window.clearInterval(taskTimer)
})

type HealthState = 'ok' | 'degraded' | 'error' | 'unknown'

const status = computed<HealthState>(() => {
  if (healthStore.error) return 'error'
  if (!healthStore.health) return 'unknown'
  return healthStore.health.status === 'ok' ? 'ok' : 'degraded'
})

const statusText = computed(
  () =>
    ({
      ok: '正常',
      degraded: '部分降级',
      error: '服务不可用',
      unknown: '检测中',
    })[status.value],
)

const statusTooltip = computed(() => {
  if (status.value === 'error') return '无法连接后端服务'
  const health = healthStore.health
  if (!health) return '正在检测服务状态'
  return [
    `DB ${health.db ? '可用' : '不可用'}`,
    `LLM ${health.llm ? '可用' : '不可用'}`,
    `Embedding ${health.embedding ? '可用' : '不可用'}`,
    `视觉模型 ${health.vision ? '可用' : '未配置'}`,
  ].join(' · ')
})

const noticeOpen = ref(false)
const canAdjustNotify = computed(() => !authStore.authEnabled || authStore.isSuperAdmin)

function openNotifySettings(): void {
  noticeOpen.value = false
  void router.push({
    path: '/settings/ai-data',
    query: { tab: 'data' },
    hash: '#notify-push',
  })
}

async function clearAllNotices(): Promise<void> {
  const total = chatStore.notices.length
  if (!total) return
  try {
    await ElMessageBox.confirm(`确定清空全部 ${total} 条通知？该操作不可恢复。`, '清空通知', {
      type: 'warning',
      confirmButtonText: '清空',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  chatStore.clearNotices()
  noticeFilter.value = 'all'
  ElMessage.success('通知已清空')
}

/* 通知中心筛选：全部 / 未读 / 异常与失败（anomaly + error） */
type NoticeFilter = 'all' | 'unread' | 'issue'
const NOTICE_FILTER_OPTIONS: Array<{ value: NoticeFilter; label: string }> = [
  { value: 'all', label: '全部' },
  { value: 'unread', label: '未读' },
  { value: 'issue', label: '异常/失败' },
]
const noticeFilter = ref<NoticeFilter>('all')
const noticeFiltersEl = ref<HTMLElement | null>(null)
const {
  indicator: noticeIndicator,
  pulse: noticePulse,
  measure: measureNoticeIndicator,
  pulseIndicator: pulseNoticeIndicator,
  observe: observeNoticeFilters,
} = useCapsuleIndicator(noticeFiltersEl, '.notice-filter-btn.active')

function setNoticeFilter(value: NoticeFilter): void {
  if (noticeFilter.value === value) return
  noticeFilter.value = value
  nextTick(() => {
    measureNoticeIndicator()
    pulseNoticeIndicator()
  })
}

watch(noticeFilter, () => {
  nextTick(() => measureNoticeIndicator())
})

watch(noticeOpen, (open) => {
  if (!open) return
  nextTick(() => {
    measureNoticeIndicator()
    observeNoticeFilters()
    document.fonts?.ready.then(() => measureNoticeIndicator()).catch(() => {})
  })
})
const DEFAULT_NOTICE_ACTIONS = [
  { key: 'handle', label: '立即处理' },
  { key: 'snooze', label: '稍后提醒' },
  { key: 'dismiss', label: '忽略' },
]

/** 稍后提醒未到期 / 已忽略的通知不进入列表（M06） */
const visibleNotices = computed(() => {
  const now = Date.now()
  return chatStore.notices.filter((item) => {
    if (item.dismissed) return false
    if (item.snoozeUntil && item.snoozeUntil > now) return false
    return true
  })
})

const noticeCounts = computed(() => {
  const all = visibleNotices.value.length
  const unread = visibleNotices.value.filter((item) => !item.read).length
  const issue = visibleNotices.value.filter(
    (item) => item.type === 'anomaly' || item.type === 'error',
  ).length
  return { all, unread, issue }
})
const filteredNotices = computed(() => {
  if (noticeFilter.value === 'unread') return visibleNotices.value.filter((item) => !item.read)
  if (noticeFilter.value === 'issue') {
    return visibleNotices.value.filter((item) => item.type === 'anomaly' || item.type === 'error')
  }
  return visibleNotices.value
})

function noticeActionsOf(item: { actions?: { key: string; label: string }[] }): { key: string; label: string }[] {
  return item.actions?.length ? item.actions : DEFAULT_NOTICE_ACTIONS
}

/** 立即处理：标记已读并按 route 跳转到对应对象（任务报告 / 简报正文等，M06） */
function handleNotice(item: { id: string; route?: string }): void {
  chatStore.actNotice(item.id, 'handle')
  noticeOpen.value = false
  if (item.route) {
    void router.push(item.route).catch(() => undefined)
  }
}

function onNoticeAction(item: { id: string; route?: string }, action: string): void {
  if (action === 'handle') {
    handleNotice(item)
    return
  }
  if (action === 'snooze') {
    chatStore.actNotice(item.id, 'snooze', 60)
    ElMessage.success('已设为 60 分钟后再提醒')
  } else if (action === 'dismiss') {
    chatStore.actNotice(item.id, 'dismiss')
  }
}
const noticeEmptyText = computed(
  () =>
    ({
      all: '暂无通知',
      unread: '没有未读通知',
      issue: '没有异常或失败通知',
    })[noticeFilter.value],
)
watch(
  () => chatStore.notices.length,
  (len) => {
    if (!len && noticeFilter.value !== 'all') noticeFilter.value = 'all'
  },
)

/* ---------- 修改密码 ---------- */
const pwdVisible = ref(false)
const pwdSaving = ref(false)
const pwdError = ref('')
const pwdForm = reactive({ oldPassword: '', newPassword: '', confirmPassword: '' })

function openPasswordDialog(): void {
  pwdForm.oldPassword = ''
  pwdForm.newPassword = ''
  pwdForm.confirmPassword = ''
  pwdError.value = ''
  pwdVisible.value = true
}

async function submitPasswordChange(): Promise<void> {
  if (pwdSaving.value) return
  pwdError.value = ''
  if (!pwdForm.oldPassword) {
    pwdError.value = '请输入原密码'
    return
  }
  if (pwdForm.newPassword.length < 6) {
    pwdError.value = passwordPolicyError(pwdForm.newPassword, {
      minLength: authStore.passwordMinLength,
      requireComplexity: authStore.passwordRequireComplexity,
    })
    return
  }
  if (pwdForm.newPassword !== pwdForm.confirmPassword) {
    pwdError.value = '两次输入的新密码不一致'
    return
  }
  if (pwdForm.newPassword === pwdForm.oldPassword) {
    pwdError.value = '新密码不能与原密码相同'
    return
  }
  pwdSaving.value = true
  try {
    await changePassword(pwdForm.oldPassword, pwdForm.newPassword)
    pwdVisible.value = false
    ElMessage.success('密码已修改，请用新密码重新登录')
    authStore.clearSession()
    window.location.replace('/login?reason=password-changed')
  } catch (error) {
    pwdError.value = error instanceof ApiError ? error.message : error instanceof Error ? error.message : '修改密码失败'
  } finally {
    pwdSaving.value = false
  }
}

/* 账号菜单：显示当前账号与角色，提供修改密码 / 用户管理 / 退出登录 */
const roleLabel = computed(() => authStore.roleLabel || '普通用户')

async function handleAccountCommand(command: string): Promise<void> {
  if (command === 'logout') {
    try {
      await ElMessageBox.confirm('退出登录后将返回登录页，本地对话缓存仍会保留。', '退出登录', {
        type: 'warning',
        confirmButtonText: '退出',
        cancelButtonText: '取消',
      })
    } catch {
      return
    }
    await authStore.logout()
    await router.replace('/login')
    return
  }
  if (command === 'password') {
    openPasswordDialog()
    return
  }
  if (command === 'users') {
    await router.push('/settings/users')
  }
}
</script>

<template>
  <header class="app-header">
    <!-- 移动端：打开左侧导航抽屉 -->
    <button
      type="button"
      class="header-menu-btn"
      aria-label="打开导航菜单"
      title="导航菜单"
      data-tour="header-menu"
      @click="emit('open-sider')"
    >
      <el-icon :size="20"><Menu /></el-icon>
    </button>
    <span class="header-mobile-brand">
      <BrandMark :size="22" decorative />
      <span class="header-mobile-brand-text">Ad Agent</span>
    </span>
    <div class="header-status" data-tour="header-status">
      <!-- 全局搜索入口（Ctrl / ⌘ + K） -->
      <el-tooltip content="全局搜索（Ctrl / ⌘ + K）" placement="bottom" :enterable="false" :show-after="0" :hide-after="0">
        <button
          type="button"
          class="header-search-btn"
          aria-label="打开全局搜索"
          @click="openCommandPalette"
        >
          <el-icon :size="15"><Search /></el-icon>
          <span>搜索</span>
          <kbd aria-hidden="true">Ctrl K</kbd>
        </button>
      </el-tooltip>
      <!-- 系统使用手册入口 -->
      <el-tooltip content="系统使用手册（图文）" placement="bottom" :enterable="false" :show-after="0" :hide-after="0">
        <button
          type="button"
          class="header-manual-btn"
          aria-label="打开系统使用手册"
          @click="router.push('/manual')"
        >
          <el-icon :size="15"><Reading /></el-icon>
          <span>使用手册</span>
        </button>
      </el-tooltip>
      <el-tooltip content="任务中心：查看运行状态、失败原因与最近报告" placement="bottom" :enterable="false" :show-after="0" :hide-after="0">
        <button
          type="button"
          class="header-task-btn"
          aria-label="打开任务中心"
          @click="taskCenterOpen = true"
        >
          <el-icon :size="15"><List /></el-icon>
          <span>任务</span>
          <i v-if="taskBadge" class="header-task-badge" aria-hidden="true">
            {{ taskBadge > 9 ? '9+' : taskBadge }}
          </i>
        </button>
      </el-tooltip>
      <!-- 移动端：右侧对话面板入口（桌面端使用悬浮竖条胶囊） -->
      <button
        v-if="showPanel"
        type="button"
        class="header-icon-btn header-panel-btn"
        aria-label="打开对话面板"
        title="搜索 / 文件 / 摘要"
        @click="emit('open-panel')"
      >
        <el-icon :size="18"><Search /></el-icon>
      </button>
      <el-dropdown trigger="click" @command="(value: ThemeMode) => themeStore.setMode(value)">
        <span class="theme-toggle" title="主题外观">
          <el-icon :size="17"><Moon v-if="themeStore.resolved === 'dark'" /><Sunny v-else /></el-icon>
        </span>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item
              v-for="option in themeOptions"
              :key="option.value"
              :command="option.value"
              :class="{ active: themeStore.mode === option.value }"
            >
              <el-icon><component :is="option.icon" /></el-icon>
              {{ option.label }}
            </el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
      <el-popover v-model:visible="noticeOpen" placement="bottom-end" :width="320" trigger="click">
        <template #reference>
          <span class="notice-bell" title="通知">
            <el-badge :value="chatStore.unreadNotices" :hidden="!chatStore.unreadNotices" :max="9">
              <el-icon :size="17"><Bell /></el-icon>
            </el-badge>
          </span>
        </template>
        <div class="notice-pop">
          <header class="notice-head">
            <strong>通知</strong>
            <div class="notice-head-actions">
              <el-link
                v-if="canAdjustNotify"
                type="primary"
                underline="never"
                title="调整通知推送设置"
                @click="openNotifySettings"
              >
                调整
              </el-link>
              <el-link
                v-if="chatStore.unreadNotices"
                type="primary"
                underline="never"
                @click="chatStore.markNoticesRead()"
              >
                全部已读
              </el-link>
              <el-link
                v-if="chatStore.notices.length"
                type="danger"
                underline="never"
                @click="clearAllNotices"
              >
                清空
              </el-link>
            </div>
          </header>
          <div ref="noticeFiltersEl" class="notice-filters" role="tablist" aria-label="通知筛选">
            <span
              class="notice-filter-indicator"
              :class="{ ready: noticeIndicator.ready, moving: noticePulse }"
              aria-hidden="true"
              :style="{
                width: `${noticeIndicator.width}px`,
                height: `${noticeIndicator.height}px`,
                transform: `translate(${noticeIndicator.left}px, ${noticeIndicator.top}px)`,
              }"
            ></span>
            <button
              v-for="option in NOTICE_FILTER_OPTIONS"
              :key="option.value"
              type="button"
              class="notice-filter-btn"
              :class="{ active: noticeFilter === option.value }"
              role="tab"
              :aria-selected="noticeFilter === option.value"
              @click="setNoticeFilter(option.value)"
            >
              <span class="notice-filter-label">{{ option.label }}</span>
              <span v-if="noticeCounts[option.value]" class="notice-filter-count">
                {{ noticeCounts[option.value] }}
              </span>
            </button>
          </div>
          <ul v-if="filteredNotices.length" class="notice-list">
            <li
              v-for="item in filteredNotices"
              :key="item.id"
              class="notice-item"
              :class="[item.type, { unread: !item.read }]"
              :title="item.route ? '点击查看对应对象' : item.read ? undefined : '点击标为已读'"
              @click="item.route ? handleNotice(item) : chatStore.markNoticeRead(item.id)"
            >
              <el-icon :size="14" class="notice-icon" :class="item.type">
                <WarningFilled v-if="item.type === 'error'" />
                <Document v-else-if="item.type === 'digest'" />
                <Bell v-else />
              </el-icon>
              <div class="notice-body">
                <p class="notice-title">{{ item.title }}</p>
                <p class="notice-detail">{{ item.detail }}</p>
                <span class="notice-time">{{ formatTime(item.ts) }}</span>
                <!-- 通知动作（M06）：立即处理 / 稍后提醒 / 忽略 -->
                <div class="notice-actions" role="group" aria-label="通知动作">
                  <button
                    v-for="action in noticeActionsOf(item)"
                    :key="action.key"
                    type="button"
                    class="notice-act"
                    :class="action.key"
                    @click.stop="onNoticeAction(item, action.key)"
                  >
                    {{ action.label }}
                  </button>
                </div>
              </div>
              <button
                type="button"
                class="notice-del"
                title="删除这条通知"
                aria-label="删除这条通知"
                @click.stop="chatStore.removeNotice(item.id)"
              >
                <el-icon :size="13"><Delete /></el-icon>
              </button>
            </li>
          </ul>
          <div v-else class="notice-empty-wrap">
            <p class="notice-empty">{{ noticeEmptyText }}</p>
            <el-link
              v-if="noticeFilter !== 'all' && chatStore.notices.length"
              type="primary"
              underline="never"
              @click="setNoticeFilter('all')"
            >
              查看全部通知
            </el-link>
          </div>
        </div>
      </el-popover>
      <el-tooltip v-if="usage" placement="bottom" :enterable="false" :show-after="0" :hide-after="0">
        <template #content>
          <div style="white-space: pre-line">{{ usageTooltip }}</div>
        </template>
        <span class="usage-capsule" :aria-label="`${usageScopeLabel}LLM 用量（近 7 天）`">今日 {{ fmtTokens(usage.today_tokens) }}</span>
      </el-tooltip>
      <el-tooltip :content="statusTooltip" placement="bottom" :enterable="false" :show-after="0" :hide-after="0">
        <span class="health">
          <i class="health-dot" :class="status" />
          {{ statusText }}
        </span>
      </el-tooltip>
      <el-dropdown
        v-if="authStore.authEnabled"
        trigger="click"
        @command="handleAccountCommand"
      >
        <span class="account-chip" :title="`${authStore.displayName} · ${roleLabel}`">
          <RoleAvatar
            :name="authStore.displayName"
            :role="authStore.user?.role ?? 'user'"
            :size="22"
          />
          <span class="account-name">{{ authStore.displayName }}</span>
          <el-icon :size="11" class="account-caret"><ArrowDown /></el-icon>
        </span>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item disabled>
              <el-icon><User /></el-icon>
              {{ roleLabel }}
            </el-dropdown-item>
            <el-dropdown-item command="password" divided>
              <el-icon><Lock /></el-icon>
              修改密码
            </el-dropdown-item>
            <el-dropdown-item v-if="authStore.isSuperAdmin" command="users">
              <el-icon><User /></el-icon>
              用户与积分管理
            </el-dropdown-item>
            <el-dropdown-item command="logout" divided>
              <el-icon><SwitchButton /></el-icon>
              退出登录
            </el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
    </div>

    <TaskCenterDrawer v-model="taskCenterOpen" />

    <!-- 修改密码 -->
    <el-dialog v-model="pwdVisible" title="修改密码" width="400px" append-to-body>
      <el-form label-position="top" @submit.prevent="submitPasswordChange">
        <el-form-item label="原密码">
          <el-input
            v-model="pwdForm.oldPassword"
            type="password"
            show-password
            autocomplete="current-password"
            placeholder="请输入当前密码"
          />
        </el-form-item>
        <el-form-item label="新密码">
          <el-input
            v-model="pwdForm.newPassword"
            type="password"
            show-password
            autocomplete="new-password"
            :placeholder="passwordPolicyHint({ minLength: authStore.passwordMinLength, requireComplexity: authStore.passwordRequireComplexity })"
          />
        </el-form-item>
        <el-form-item label="确认新密码">
          <el-input
            v-model="pwdForm.confirmPassword"
            type="password"
            show-password
            autocomplete="new-password"
            placeholder="请再次输入新密码"
            @keyup.enter="submitPasswordChange"
          />
        </el-form-item>
      </el-form>
      <p v-if="pwdError" class="pwd-error">{{ pwdError }}</p>
      <p class="pwd-hint">修改成功后当前登录会失效，需要用新密码重新登录。</p>
      <template #footer>
        <el-button @click="pwdVisible = false">取消</el-button>
        <el-button type="primary" :loading="pwdSaving" @click="submitPasswordChange">确认修改</el-button>
      </template>
    </el-dialog>
  </header>
</template>
