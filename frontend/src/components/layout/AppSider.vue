<script setup lang="ts">
import { computed, onMounted } from 'vue'

import { AlarmClock, ChatDotRound, DataAnalysis, DocumentChecked, Expand, Fold, Setting } from '@element-plus/icons-vue'
import { useRoute, useRouter } from 'vue-router'

import { useChatStore } from '@/stores/chat'
import { useTasksStore } from '@/stores/tasks'

defineProps<{ collapsed: boolean }>()
const emit = defineEmits<{ (event: 'toggle'): void }>()

const route = useRoute()
const router = useRouter()
const chatStore = useChatStore()
const tasksStore = useTasksStore()
const active = computed(() => route.path)

function openTasksPage(): void {
  if (route.path !== '/tasks') void router.push('/tasks')
}

function taskDotClass(status: string): string {
  return status === 'success' ? 'ok' : status === 'failed' ? 'error' : 'idle'
}

/** 侧栏对话历史：最近的提问，带相对时间 */
const history = computed(() =>
  chatStore.messages
    .filter((message) => message.role === 'user' && message.status === 'success' && message.text)
    .slice(-12)
    .reverse(),
)

function relativeTime(ts?: number): string {
  if (!ts) return ''
  const seconds = Math.max(1, Math.round((Date.now() - ts) / 1000))
  if (seconds < 60) return '刚刚'
  const minutes = Math.round(seconds / 60)
  if (minutes < 60) return `${minutes} 分钟前`
  const hours = Math.round(minutes / 60)
  if (hours < 24) return `${hours} 小时前`
  return `${Math.round(hours / 24)} 天前`
}

function openMessage(id: string): void {
  chatStore.highlightMessage(id)
  if (route.path !== '/chat') void router.push('/chat')
}

onMounted(() => {
  void tasksStore.load()
})
</script>

<template>
  <aside class="app-sider" :class="{ collapsed }">
    <div class="sider-head" :class="{ collapsed }">
      <div class="brand-mark" aria-label="Ad Agent">
        <svg viewBox="0 0 32 32" width="32" height="32" role="img" aria-hidden="true">
          <rect width="32" height="32" rx="8" fill="#21262d" stroke="#30363d" />
          <rect x="7" y="17" width="4" height="8" rx="1.5" fill="#e6edf3" />
          <rect x="14" y="12" width="4" height="13" rx="1.5" fill="#e6edf3" />
          <rect x="21" y="7" width="4" height="18" rx="1.5" fill="#4493f8" />
        </svg>
      </div>
      <span v-if="!collapsed" class="sider-brand">Ad Agent</span>
      <el-button v-if="!collapsed" text class="sider-toggle" title="收起侧栏" @click="emit('toggle')">
        <el-icon><Fold /></el-icon>
      </el-button>
    </div>

    <el-button v-if="collapsed" text class="sider-toggle rail" title="展开侧栏" @click="emit('toggle')">
      <el-icon><Expand /></el-icon>
    </el-button>

    <el-menu :default-active="active" :collapse="collapsed" router class="sider-menu">
      <el-menu-item index="/chat">
        <el-icon><ChatDotRound /></el-icon>
        <template #title>智能问数</template>
      </el-menu-item>
      <el-menu-item index="/dashboard">
        <el-icon><DataAnalysis /></el-icon>
        <template #title>
          <span class="menu-title">数据看板</span>
        </template>
      </el-menu-item>
      <el-menu-item index="/eval">
        <el-icon><DocumentChecked /></el-icon>
        <template #title>
          <span class="menu-title">评估报告</span>
        </template>
      </el-menu-item>
      <el-menu-item index="/tasks">
        <el-icon><AlarmClock /></el-icon>
        <template #title>定时任务</template>
      </el-menu-item>
      <el-menu-item index="/settings">
        <el-icon><Setting /></el-icon>
        <template #title>设置</template>
      </el-menu-item>
    </el-menu>

    <!-- 定时任务（分组列表，点击进入任务页） -->
    <div v-if="!collapsed" class="sider-history sider-tasks">
      <p class="sider-history-title">
        定时任务
        <button class="sider-task-manage" type="button" title="管理定时任务" @click="openTasksPage">
          <el-icon :size="13"><AlarmClock /></el-icon>
          <span>管理</span>
        </button>
      </p>
      <template v-if="tasksStore.tasks.length">
        <button
          v-for="task in tasksStore.tasks.slice(0, 6)"
          :key="task.id"
          class="sider-history-item"
          type="button"
          @click="openTasksPage"
        >
          <span class="sider-history-text">
            <i class="task-dot" :class="taskDotClass(task.last_status)" :data-enabled="task.enabled" />
            {{ task.name }}
          </span>
          <span class="sider-history-time">{{ task.enabled ? `每日 ${task.time}` : '已停用' }}</span>
        </button>
      </template>
      <p v-else class="sider-task-empty">暂无定时任务</p>
    </div>

    <!-- 对话历史（排版参考暗色工作台：分组列表 + 相对时间） -->
    <div v-if="!collapsed && history.length" class="sider-history">
      <p class="sider-history-title">对话</p>
      <button
        v-for="item in history"
        :key="item.id"
        class="sider-history-item"
        type="button"
        @click="openMessage(item.id)"
      >
        <span class="sider-history-text">{{ item.text }}</span>
        <span class="sider-history-time">{{ relativeTime(item.ts) }}</span>
      </button>
    </div>

  </aside>
</template>
