<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import { ArrowDown, Bell, Delete, Monitor, Moon, SwitchButton, Sunny, User, WarningFilled } from '@element-plus/icons-vue'

import { ElMessage, ElMessageBox } from 'element-plus'
import { useRouter } from 'vue-router'

import { getUsageSummary } from '@/api'
import type { UsageSummary } from '@/api/types'
import RoleAvatar from '@/components/common/RoleAvatar.vue'
import { useAuthStore } from '@/stores/auth'
import { useChatStore } from '@/stores/chat'
import { useHealthStore } from '@/stores/health'
import { useThemeStore, type ThemeMode } from '@/stores/theme'

const router = useRouter()
const authStore = useAuthStore()
const healthStore = useHealthStore()
const chatStore = useChatStore()
const themeStore = useThemeStore()
let timer: number | undefined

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

const usageTooltip = computed(() => {
  if (!usage.value) return '用量统计不可用'
  const lines = usage.value.items
    .slice(0, 7)
    .map((item) => `${item.date.slice(5)}：${item.total_tokens.toLocaleString()} tokens`)
  return ['近 7 天 LLM 用量', ...lines, `合计 ${usage.value.total_tokens.toLocaleString()} tokens · ${usage.value.requests} 次请求`].join('\n')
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
  window.addEventListener('ad-agent:settings-updated', refreshHealth)
  timer = window.setInterval(refreshHealth, 60_000)
})

onBeforeUnmount(() => {
  window.removeEventListener('ad-agent:settings-updated', refreshHealth)
  if (timer) window.clearInterval(timer)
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
      ok: '服务正常',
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
  ElMessage.success('通知已清空')
}

/* 账号菜单：显示当前账号与角色，提供退出登录 */
const roleLabel = computed(() => (authStore.isAdmin ? '管理员' : '普通用户'))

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
  if (command === 'users') {
    await router.push('/settings/users')
  }
}
</script>

<template>
  <header class="app-header">
    <div class="header-status">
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
      <el-popover placement="bottom-end" :width="320" trigger="click">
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
                v-if="chatStore.unreadNotices"
                type="primary"
                :underline="false"
                @click="chatStore.markNoticesRead()"
              >
                全部已读
              </el-link>
              <el-link
                v-if="chatStore.notices.length"
                type="danger"
                :underline="false"
                @click="clearAllNotices"
              >
                清空
              </el-link>
            </div>
          </header>
          <ul v-if="chatStore.notices.length" class="notice-list">
            <li
              v-for="item in chatStore.notices"
              :key="item.id"
              class="notice-item"
              :class="[item.type, { unread: !item.read }]"
              :title="item.read ? undefined : '点击标为已读'"
              @click="chatStore.markNoticeRead(item.id)"
            >
              <el-icon :size="14" class="notice-icon" :class="item.type">
                <WarningFilled v-if="item.type === 'error'" />
                <Bell v-else />
              </el-icon>
              <div class="notice-body">
                <p class="notice-title">{{ item.title }}</p>
                <p class="notice-detail">{{ item.detail }}</p>
                <span class="notice-time">{{ formatTime(item.ts) }}</span>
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
          <p v-else class="notice-empty">暂无通知</p>
        </div>
      </el-popover>
      <el-tooltip v-if="usage" placement="bottom">
        <template #content>
          <div style="white-space: pre-line">{{ usageTooltip }}</div>
        </template>
        <span class="usage-capsule" title="LLM 用量">⚡ {{ fmtTokens(usage.today_tokens) }}</span>
      </el-tooltip>
      <el-tooltip :content="statusTooltip" placement="bottom">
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
            :role="authStore.isAdmin ? 'admin' : 'user'"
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
            <el-dropdown-item v-if="authStore.isAdmin" command="users" divided>
              <el-icon><User /></el-icon>
              用户管理
            </el-dropdown-item>
            <el-dropdown-item command="logout" :divided="!authStore.isAdmin">
              <el-icon><SwitchButton /></el-icon>
              退出登录
            </el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
    </div>
  </header>
</template>
