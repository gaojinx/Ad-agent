<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import { Bell, Monitor, Moon, Plus, Sunny, WarningFilled } from '@element-plus/icons-vue'

import { getHealth } from '@/api'
import type { HealthResponse } from '@/api/types'
import { useChatStore } from '@/stores/chat'
import { useThemeStore, type ThemeMode } from '@/stores/theme'

const health = ref<HealthResponse | null>(null)
const healthError = ref(false)
const chatStore = useChatStore()
const themeStore = useThemeStore()
let timer: number | undefined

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

async function loadHealth(): Promise<void> {
  try {
    health.value = await getHealth()
    healthError.value = false
  } catch {
    healthError.value = true
  }
}

onMounted(() => {
  void loadHealth()
  window.addEventListener('ad-agent:settings-updated', handleSettingsUpdated)
  timer = window.setInterval(() => {
    void loadHealth()
  }, 60_000)
})

onBeforeUnmount(() => {
  window.removeEventListener('ad-agent:settings-updated', handleSettingsUpdated)
  if (timer) window.clearInterval(timer)
})

function handleSettingsUpdated(): void {
  void loadHealth()
}

function startNewConversation(): void {
  chatStore.newConversation()
}

type HealthState = 'ok' | 'degraded' | 'error' | 'unknown'

const status = computed<HealthState>(() => {
  if (healthError.value) return 'error'
  if (!health.value) return 'unknown'
  return health.value.status === 'ok' ? 'ok' : 'degraded'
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
  if (!health.value) return '正在检测服务状态'
  return [
    `DB ${health.value.db ? '可用' : '不可用'}`,
    `LLM ${health.value.llm ? '可用' : '不可用'}`,
    `Embedding ${health.value.embedding ? '可用' : '不可用'}`,
  ].join(' · ')
})
</script>

<template>
  <header class="app-header">
    <div class="header-status">
      <el-button size="small" :icon="Plus" class="new-conversation" @click="startNewConversation">
        新对话
      </el-button>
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
            <el-link
              v-if="chatStore.notices.length"
              type="primary"
              :underline="false"
              @click="chatStore.markNoticesRead()"
            >
              全部已读
            </el-link>
          </header>
          <ul v-if="chatStore.notices.length" class="notice-list">
            <li v-for="item in chatStore.notices" :key="item.id" :class="{ unread: !item.read }">
              <el-icon :size="14" class="notice-icon" :class="item.type">
                <WarningFilled v-if="item.type === 'error'" />
                <Bell v-else />
              </el-icon>
              <div class="notice-body">
                <p class="notice-title">{{ item.title }}</p>
                <p class="notice-detail">{{ item.detail }}</p>
                <span class="notice-time">{{ formatTime(item.ts) }}</span>
              </div>
            </li>
          </ul>
          <p v-else class="notice-empty">暂无通知</p>
        </div>
      </el-popover>
      <el-tooltip :content="statusTooltip" placement="bottom">
        <span class="health">
          <i class="health-dot" :class="status" />
          {{ statusText }}
        </span>
      </el-tooltip>
    </div>
  </header>
</template>
