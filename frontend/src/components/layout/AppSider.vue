<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  AlarmClock,
  ChatDotRound,
  DataAnalysis,
  Delete,
  DocumentChecked,
  Expand,
  Fold,
  MagicStick,
  Plus,
  Search,
  Setting,
} from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useRoute, useRouter } from 'vue-router'

import { useChatStore } from '@/stores/chat'
import { useSkillsStore } from '@/stores/skills'
import { useTasksStore } from '@/stores/tasks'

defineProps<{ collapsed: boolean }>()
const emit = defineEmits<{ (event: 'toggle'): void }>()

const route = useRoute()
const router = useRouter()
const chatStore = useChatStore()
const tasksStore = useTasksStore()
const skillsStore = useSkillsStore()
const active = computed(() => route.path)
const trashCount = computed(
  () => chatStore.trashCount + tasksStore.trashCount + skillsStore.trashCount,
)

onMounted(() => {
  void tasksStore.loadTrash()
  void skillsStore.loadTrash()
})

/** 批量管理态：显示搜索框、复选框与批量删除栏 */
const managing = ref(false)
const keyword = ref('')
const selected = ref<string[]>([])

const filteredConversations = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  if (!kw) return chatStore.sortedConversations
  return chatStore.sortedConversations.filter((conv) => {
    if (conv.title.toLowerCase().includes(kw)) return true
    return conv.messages.some((message) =>
      `${message.text}\n${message.response?.report ?? ''}`.toLowerCase().includes(kw),
    )
  })
})

const allSelected = computed(
  () =>
    filteredConversations.value.length > 0 &&
    filteredConversations.value.every((conv) => selected.value.includes(conv.id)),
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

function toggleManage(): void {
  managing.value = !managing.value
  selected.value = []
}

function toggleSelect(id: string): void {
  selected.value = selected.value.includes(id)
    ? selected.value.filter((item) => item !== id)
    : [...selected.value, id]
}

function toggleAll(): void {
  if (allSelected.value) {
    const visible = new Set(filteredConversations.value.map((conv) => conv.id))
    selected.value = selected.value.filter((id) => !visible.has(id))
    return
  }
  selected.value = [
    ...new Set([...selected.value, ...filteredConversations.value.map((conv) => conv.id)]),
  ]
}

function openConversation(id: string): void {
  chatStore.openConversation(id)
  if (route.path !== '/chat') void router.push('/chat')
}

function newConversation(): void {
  chatStore.newConversation()
  if (route.path !== '/chat') void router.push('/chat')
}

async function deleteOne(id: string): Promise<void> {
  if (chatStore.conversationHasPending(id)) {
    ElMessage.warning('该对话正在生成回答，请稍后再删除')
    return
  }
  const conv = chatStore.conversations.find((item) => item.id === id)
  try {
    await ElMessageBox.confirm(
      `删除对话「${conv?.title ?? ''}」？将移入回收站保留 30 天，期间可恢复。`,
      '删除对话',
      { type: 'warning', confirmButtonText: '移入回收站', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  if (chatStore.deleteConversation(id)) ElMessage.success('已移入回收站')
}

async function deleteSelected(): Promise<void> {
  if (!selected.value.length) return
  const ids = selected.value.filter((id) => !chatStore.conversationHasPending(id))
  const skipped = selected.value.length - ids.length
  if (!ids.length) {
    ElMessage.warning('选中的对话正在生成回答，请稍后再删除')
    return
  }
  try {
    await ElMessageBox.confirm(
      `删除选中的 ${ids.length} 个对话？将移入回收站保留 30 天，期间可恢复。`,
      '批量删除',
      { type: 'warning', confirmButtonText: '移入回收站', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  const removed = chatStore.deleteConversations(ids)
  selected.value = []
  ElMessage.success(
    skipped
      ? `已移入回收站 ${removed} 个，跳过 ${skipped} 个进行中的对话`
      : `已移入回收站 ${removed} 个对话`,
  )
}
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
      <el-menu-item index="/skills">
        <el-icon><MagicStick /></el-icon>
        <template #title>技能</template>
      </el-menu-item>
      <el-menu-item index="/trash">
        <el-icon><Delete /></el-icon>
        <template #title>
          <span class="menu-title">回收站</span>
          <span v-if="trashCount" class="menu-badge">{{ trashCount }}</span>
        </template>
      </el-menu-item>
    </el-menu>

    <!-- 对话列表：一个对话一条入口，支持搜索与批量删除 -->
    <div v-if="!collapsed" class="sider-history">
      <div class="sider-history-head">
        <p class="sider-history-title">对话</p>
        <el-button
          text
          size="small"
          class="sider-new-btn"
          :icon="Plus"
          title="新对话"
          aria-label="新对话"
          @click="newConversation"
        />
        <el-input
          v-model="keyword"
          size="small"
          clearable
          placeholder="筛选"
          class="sider-search"
        >
          <template #prefix>
            <el-icon><Search /></el-icon>
          </template>
        </el-input>
        <el-button text size="small" class="sider-manage-btn" @click="toggleManage">
          {{ managing ? '完成' : '管理' }}
        </el-button>
      </div>

      <ul v-if="filteredConversations.length" class="sider-conv-list">
        <li
          v-for="conv in filteredConversations"
          :key="conv.id"
          class="sider-conv-item"
          :class="{ active: conv.id === chatStore.activeConversationId, managing }"
        >
          <el-checkbox
            v-if="managing"
            :model-value="selected.includes(conv.id)"
            class="sider-conv-check"
            @click.stop
            @change="toggleSelect(conv.id)"
          />
          <button
            type="button"
            class="sider-conv-main"
            @click="managing ? toggleSelect(conv.id) : openConversation(conv.id)"
          >
            <span class="sider-conv-title" :title="conv.title">{{ conv.title }}</span>
            <span class="sider-conv-time">{{ relativeTime(conv.updatedAt) }}</span>
          </button>
          <el-button
            v-if="!managing"
            text
            size="small"
            class="sider-conv-delete"
            title="删除对话"
            @click.stop="deleteOne(conv.id)"
          >
            <el-icon :size="13"><Delete /></el-icon>
          </el-button>
        </li>
      </ul>
      <p v-else class="sider-conv-empty">{{ keyword ? '没有匹配的对话' : '暂无对话' }}</p>

      <div v-if="managing" class="sider-batch-bar">
        <el-checkbox :model-value="allSelected" @change="toggleAll">全选</el-checkbox>
        <el-button
          size="small"
          type="danger"
          plain
          :disabled="!selected.length"
          @click="deleteSelected"
        >
          删除{{ selected.length ? ` ${selected.length}` : '' }}
        </el-button>
      </div>
    </div>

    <!-- 设置（置底，点击展开二级菜单） -->
    <el-menu :default-active="active" :collapse="collapsed" router class="sider-menu sider-settings">
      <el-sub-menu index="settings-group">
        <template #title>
          <el-icon><Setting /></el-icon>
          <span>设置</span>
        </template>
        <el-menu-item index="/settings/model">AI 模型</el-menu-item>
        <el-menu-item index="/settings/datasource">数据源</el-menu-item>
        <el-menu-item index="/settings/appearance">外观设置</el-menu-item>
        <el-menu-item index="/settings/data">数据管理</el-menu-item>
      </el-sub-menu>
    </el-menu>
  </aside>
</template>
