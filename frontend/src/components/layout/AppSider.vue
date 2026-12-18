<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import {
  AlarmClock,
  ChatDotRound,
  Close,
  DataAnalysis,
  Delete,
  Document,
  DocumentChecked,
  EditPen,
  Expand,
  Fold,
  MagicStick,
  Plus,
  Search,
  Setting,
  Share,
  Star,
} from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { SessionSearchItem } from '@/api/types'
import { useRoute, useRouter } from 'vue-router'

import ShareManagerDialog from '@/components/ShareManagerDialog.vue'
import BrandMark from '@/components/common/BrandMark.vue'
import { getPendingKnowledge, searchSessions } from '@/api'
import { useIsMobile } from '@/composables/useIsMobile'
import { useAuthStore } from '@/stores/auth'
import { useChatStore } from '@/stores/chat'
import { useSkillsStore } from '@/stores/skills'
import { useTasksStore } from '@/stores/tasks'

defineProps<{ collapsed: boolean; mobileOpen?: boolean }>()
const emit = defineEmits<{ (event: 'toggle'): void; (event: 'close'): void }>()

const isMobile = useIsMobile()

/** 移动端点击菜单项后收起抽屉；桌面端保持原行为 */
function closeDrawerIfMobile(): void {
  if (isMobile.value) emit('close')
}

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const chatStore = useChatStore()
const tasksStore = useTasksStore()
const skillsStore = useSkillsStore()
const active = computed(() => route.path)
const pendingKnowledgeCount = ref(0)
const shareDialogVisible = ref(false)
const shareSessionId = ref('')
const shareSessionTitle = ref('')

function openSessionShare(conv: { id: string; title: string }): void {
  shareSessionId.value = conv.id
  shareSessionTitle.value = conv.title || '未命名会话'
  shareDialogVisible.value = true
}
/** 刚点开的会话：短暂上浮（阴影/轻微放大），配合排序位移动画 */
const liftingId = ref('')
let liftTimer: number | undefined

onBeforeUnmount(() => {
  if (liftTimer) window.clearTimeout(liftTimer)
  if (searchTimer) window.clearTimeout(searchTimer)
  window.removeEventListener('knowledge-pending-changed', refreshPendingKnowledge)
})
const trashCount = computed(
  () => chatStore.trashCount + tasksStore.trashCount + skillsStore.trashCount,
)

function refreshPendingKnowledge(): void {
  void getPendingKnowledge()
    .then((result) => {
      pendingKnowledgeCount.value = result.items.length
    })
    .catch(() => {
      // 知识库接口不可用时不影响导航
    })
}

onMounted(() => {
  // 未登录时不发任何业务请求，避免登录页被 401 通知刷屏
  if (!authStore.loggedIn) return
  // 回收站页面仅管理员可见，普通用户不必请求回收站数据
  if (authStore.isAdmin || !authStore.authEnabled) {
    void tasksStore.loadTrash()
    void skillsStore.loadTrash()
    void chatStore.syncTrashFromServer()
    refreshPendingKnowledge()
  }
  // 侧栏对话列表以服务端数据库为准：启动时同步一次（只拉列表，消息点开再加载）
  chatStore.flushDeletedSessionsToServer()
  void chatStore.syncSessionsFromServer()
  // 通知中心也以后端为准：本地历史通知首次会补传，清缓存后仍能恢复
  void chatStore.syncNoticesFromServer()
  // 任务列表带回最近运行追踪码，用于补齐历史任务对话（普通用户只拿到自己的任务）
  void tasksStore.load().then(() => chatStore.syncTaskTraces(tasksStore.tasks))
  window.addEventListener('knowledge-pending-changed', refreshPendingKnowledge)
})

/** 批量管理态：显示搜索框、复选框与批量删除栏 */
const managing = ref(false)
const keyword = ref('')
const searchFocused = ref(false)
// 浏览器密码管理器偶尔会把保存的登录用户名（如 admin）自动填到第一个文本输入框；
// 搜索框未聚焦时出现非空值只能是外部自动填充，直接丢弃，避免污染对话筛选。
watch(keyword, (value) => {
  if (value && !searchFocused.value) keyword.value = ''
})
const selected = ref<string[]>([])

/* ---------- 历史消息全文搜索（后端 chat_turn LIKE，覆盖未加载到本地的早期会话） ---------- */
const messageHits = ref<SessionSearchItem[]>([])
const searchingMessages = ref(false)
let searchSeq = 0
let searchTimer: number | undefined

function clearMessageSearch(): void {
  searchSeq += 1
  if (searchTimer) window.clearTimeout(searchTimer)
  searchTimer = undefined
  searchingMessages.value = false
  messageHits.value = []
}

watch(keyword, (value) => {
  const q = value.trim()
  if (searchTimer) window.clearTimeout(searchTimer)
  if (q.length < 2) {
    clearMessageSearch()
    return
  }
  searchTimer = window.setTimeout(() => {
    const seq = ++searchSeq
    searchingMessages.value = true
    void searchSessions(q, 20)
      .then((result) => {
        if (seq !== searchSeq) return
        messageHits.value = result.items
      })
      .catch(() => {
        if (seq === searchSeq) messageHits.value = []
      })
      .finally(() => {
        if (seq === searchSeq) searchingMessages.value = false
      })
  }, 280)
})

function openSearchHit(item: SessionSearchItem): void {
  void openConversation(item.session_id, item.title || '未命名会话')
}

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

async function openConversation(id: string, title?: string): Promise<void> {
  const beforeTop = new Map<string, number>()
  document.querySelectorAll<HTMLElement>('.sider-conv-item').forEach((el) => {
    if (el.dataset.convId) beforeTop.set(el.dataset.convId, el.getBoundingClientRect().top)
  })
  // 不阻塞侧栏动效：消息在后台加载，activeId 已同步切换
  void chatStore.openConversation(id, title)
  liftingId.value = id
  if (liftTimer) window.clearTimeout(liftTimer)
  liftTimer = window.setTimeout(() => {
    liftingId.value = ''
  }, 500)
  if (route.path !== '/chat') void router.push('/chat')
  closeDrawerIfMobile()

  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
  // FLIP：点击项快速上浮（先快后慢），其余被挤开的会话同步下滑
  void nextTick(() => {
    document.querySelectorAll<HTMLElement>('.sider-conv-item').forEach((el) => {
      const convId = el.dataset.convId
      if (!convId) return
      const oldTop = beforeTop.get(convId)
      if (oldTop === undefined) return
      const delta = oldTop - el.getBoundingClientRect().top
      if (Math.abs(delta) < 1) return
      const isSource = convId === id
      el.animate(
        [{ transform: `translateY(${delta}px)` }, { transform: 'translateY(0)' }],
        {
          duration: isSource ? 440 : 320,
          easing: isSource ? 'cubic-bezier(0.16, 1, 0.3, 1)' : 'cubic-bezier(0.22, 1, 0.36, 1)',
          fill: 'none',
        },
      )
    })
  })
}

function newConversation(): void {
  const beforeId = chatStore.activeConversationId
  chatStore.newConversation()
  // 已有空白会话时 store 会早退，此时给一次明确提示，避免“点了没反应”
  if (chatStore.activeConversationId === beforeId) {
    ElMessage({ message: '当前已是新对话，直接输入即可', type: 'info', duration: 1600 })
  }
  if (route.path !== '/chat') void router.push('/chat')
  closeDrawerIfMobile()
  // 路由切换后把焦点交给输入框
  window.setTimeout(() => document.querySelector<HTMLTextAreaElement>('textarea')?.focus(), 80)
}

function onMenuSelect(): void {
  closeDrawerIfMobile()
}

/** 悬停即预取目标页 chunk，点击时无需等待网络，也不在后台空转解析大依赖 */
const PREFETCH_VIEWS: Record<string, () => Promise<unknown>> = {
  '/dashboard': () => import('@/views/DashboardView.vue'),
  '/eval': () => import('@/views/EvalView.vue'),
  '/tasks': () => import('@/views/TasksView.vue'),
  '/skills': () => import('@/views/SkillsView.vue'),
  '/knowledge': () => import('@/views/KnowledgeView.vue'),
  '/trash': () => import('@/views/TrashView.vue'),
  '/settings/personal': () => import('@/views/SettingsHubView.vue'),
  '/settings/ai-data': () => import('@/views/SettingsHubView.vue'),
  '/settings/users': () => import('@/views/SettingsHubView.vue'),
  '/settings/conversations': () => import('@/views/SettingsHubView.vue'),
  '/settings/ops': () => import('@/views/OpsView.vue'),
}

function prefetchView(path: string): void {
  void PREFETCH_VIEWS[path]?.()
}

async function renameOne(id: string): Promise<void> {
  const conv = chatStore.conversations.find((item) => item.id === id)
  if (!conv) return
  try {
    const { value } = await ElMessageBox.prompt('修改对话名称', '重命名对话', {
      confirmButtonText: '保存',
      cancelButtonText: '取消',
      inputValue: conv.title,
      inputValidator: (input: string) => Boolean(input.trim()) || '名称不能为空',
    })
    if (chatStore.renameConversation(id, value)) ElMessage.success('已重命名')
  } catch {
    /* 用户取消 */
  }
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
  <aside class="app-sider" :class="{ collapsed, 'mobile-open': mobileOpen }">
    <div class="sider-head" :class="{ collapsed }">
      <div class="brand-mark">
        <BrandMark :size="32" />
      </div>
      <span v-if="!collapsed" class="sider-brand">Ad Agent</span>
      <el-button
        v-if="!collapsed"
        text
        class="sider-toggle"
        :title="isMobile ? '关闭菜单' : '收起侧栏'"
        :aria-label="isMobile ? '关闭菜单' : '收起侧栏'"
        @click="emit('toggle')"
      >
        <el-icon><Close v-if="isMobile" /><Fold v-else /></el-icon>
      </el-button>
    </div>

    <el-button v-if="collapsed" text class="sider-toggle rail" title="展开侧栏" @click="emit('toggle')">
      <el-icon><Expand /></el-icon>
    </el-button>

    <el-menu
      :default-active="active"
      :collapse="collapsed"
      :collapse-transition="false"
      router
      class="sider-menu sider-main-menu"
      data-tour="nav-menu"
      @select="onMenuSelect"
    >
      <el-menu-item index="/chat" data-tour="nav-chat" @mouseenter="prefetchView('/chat')">
        <el-icon><ChatDotRound /></el-icon>
        <template #title>
          <span class="menu-title">智能问数</span>
          <button
            type="button"
            class="menu-new-btn"
            title="新对话"
            aria-label="新对话"
            @click.stop.prevent="newConversation"
          >
            <el-icon :size="12"><Plus /></el-icon>
          </button>
        </template>
      </el-menu-item>
      <el-menu-item index="/dashboard" data-tour="nav-dashboard" @mouseenter="prefetchView('/dashboard')">
        <el-icon><DataAnalysis /></el-icon>
        <template #title>
          <span class="menu-title">数据看板</span>
        </template>
      </el-menu-item>
      <el-menu-item
        v-if="authStore.isAdmin || !authStore.authEnabled"
        index="/eval"
        @mouseenter="prefetchView('/eval')"
      >
        <el-icon><DocumentChecked /></el-icon>
        <template #title>
          <span class="menu-title">评估报告</span>
        </template>
      </el-menu-item>
      <el-menu-item index="/tasks" @mouseenter="prefetchView('/tasks')">
        <el-icon><AlarmClock /></el-icon>
        <template #title>定时任务</template>
      </el-menu-item>
      <el-menu-item index="/skills" @mouseenter="prefetchView('/skills')">
        <el-icon><MagicStick /></el-icon>
        <template #title>技能</template>
      </el-menu-item>
      <el-menu-item
        v-if="authStore.isAdmin || !authStore.authEnabled"
        index="/knowledge"
        @mouseenter="prefetchView('/knowledge')"
      >
        <el-icon><Document /></el-icon>
        <template #title>
          <span class="menu-title">知识库</span>
          <span v-if="pendingKnowledgeCount" class="menu-badge">{{ pendingKnowledgeCount }}</span>
        </template>
      </el-menu-item>
      <el-menu-item
        v-if="authStore.isAdmin || !authStore.authEnabled"
        index="/trash"
        @mouseenter="prefetchView('/trash')"
      >
        <el-icon><Delete /></el-icon>
        <template #title>
          <span class="menu-title">回收站</span>
          <span v-if="trashCount" class="menu-badge">{{ trashCount }}</span>
        </template>
      </el-menu-item>
    </el-menu>

    <!-- 对话列表：一个对话一条入口，支持搜索与批量删除；折叠时淡出但不销毁 DOM -->
    <div class="sider-history" :class="{ 'is-hidden': collapsed }" :inert="collapsed">
      <div class="sider-history-head">
        <p class="sider-history-title">对话</p>
        <el-input
          v-model="keyword"
          size="small"
          type="search"
          name="conversation-filter"
          autocomplete="off"
          autocapitalize="off"
          spellcheck="false"
          data-lpignore="true"
          data-1p-ignore="true"
          data-form-type="other"
          clearable
          placeholder="筛选"
          class="sider-search"
          @focus="searchFocused = true"
          @blur="searchFocused = false"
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
          :data-conv-id="conv.id"
          class="sider-conv-item"
          :class="{ active: conv.id === chatStore.activeConversationId, managing, lifting: conv.id === liftingId }"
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
            @click="managing ? toggleSelect(conv.id) : openConversation(conv.id, conv.title)"
          >
            <span class="sider-conv-title" :title="conv.title">
              <el-icon v-if="conv.pinned" :size="11" class="sider-conv-star">
                <Star />
              </el-icon>
              <el-icon v-else-if="conv.taskId" :size="11" class="sider-conv-task">
                <AlarmClock />
              </el-icon>
              {{ conv.title }}
            </span>
            <span class="sider-conv-time">{{ relativeTime(conv.updatedAt) }}</span>
          </button>
          <div v-if="!managing" class="sider-conv-actions">
            <el-button
              text
              size="small"
              class="sider-conv-share"
              title="分享对话"
              @click.stop="openSessionShare(conv)"
            >
              <el-icon :size="13"><Share /></el-icon>
            </el-button>
            <el-button
              text
              size="small"
              class="sider-conv-pin"
              :class="{ pinned: conv.pinned }"
              :title="conv.pinned ? '取消置顶' : '置顶'"
              @click.stop="chatStore.togglePinned(conv.id)"
            >
              <el-icon :size="13"><Star /></el-icon>
            </el-button>
            <el-button
              text
              size="small"
              class="sider-conv-rename"
              title="重命名"
              @click.stop="renameOne(conv.id)"
            >
              <el-icon :size="13"><EditPen /></el-icon>
            </el-button>
            <el-button
              text
              size="small"
              class="sider-conv-delete"
              title="删除对话"
              @click.stop="deleteOne(conv.id)"
            >
              <el-icon :size="13"><Delete /></el-icon>
            </el-button>
          </div>
        </li>
      </ul>
      <p v-else class="sider-conv-empty">
        {{ chatStore.syncingSessions ? '正在加载对话…' : keyword ? '没有匹配的对话' : '暂无对话' }}
      </p>

      <div v-if="keyword.trim().length >= 2 && !managing" class="sider-msg-hits">
        <div class="sider-msg-head">
          <span>历史消息命中</span>
          <span class="sider-msg-count">
            {{ searchingMessages ? '搜索中…' : `${messageHits.length} 条` }}
          </span>
        </div>
        <p v-if="!searchingMessages && !messageHits.length" class="sider-msg-empty">
          没有在历史问答内容中找到「{{ keyword.trim() }}」
        </p>
        <button
          v-for="hit in messageHits.slice(0, 8)"
          :key="`${hit.session_id}-${hit.seq}`"
          type="button"
          class="sider-msg-item"
          :title="hit.question"
          @click="openSearchHit(hit)"
        >
          <span class="sider-msg-meta">
            {{ hit.title || '未命名会话' }} · 第 {{ hit.seq }} 轮
          </span>
          <span class="sider-msg-question">{{ hit.question }}</span>
          <span v-if="hit.answer" class="sider-msg-answer">{{ hit.answer }}</span>
        </button>
        <p v-if="messageHits.length > 8" class="sider-msg-more">
          共 {{ messageHits.length }} 条，仅显示前 8 条
        </p>
      </div>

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
    <el-menu
      :default-active="active"
      :collapse="collapsed"
      :collapse-transition="false"
      router
      class="sider-menu sider-settings"
      @select="onMenuSelect"
    >
      <el-sub-menu index="settings-group">
        <template #title>
          <el-icon><Setting /></el-icon>
          <span>设置</span>
        </template>
        <el-menu-item
          index="/settings/personal"
          @mouseenter="prefetchView('/settings/personal')"
        >
          个人设置
        </el-menu-item>
        <el-menu-item
          v-if="authStore.isSuperAdmin || !authStore.authEnabled"
          index="/settings/ai-data"
          @mouseenter="prefetchView('/settings/ai-data')"
        >
          AI 与数据
        </el-menu-item>
        <el-menu-item
          v-if="authStore.isSuperAdmin || !authStore.authEnabled"
          index="/settings/users"
          @mouseenter="prefetchView('/settings/users')"
        >
          用户与积分
        </el-menu-item>
        <el-menu-item
          v-if="authStore.isAdmin || !authStore.authEnabled"
          index="/settings/conversations"
          @mouseenter="prefetchView('/settings/conversations')"
        >
          对话与反馈
        </el-menu-item>
        <el-menu-item
          v-if="authStore.isAdmin || !authStore.authEnabled"
          index="/settings/ops"
          @mouseenter="prefetchView('/settings/ops')"
        >
          运营看板
        </el-menu-item>
      </el-sub-menu>
    </el-menu>

    <ShareManagerDialog
      v-model="shareDialogVisible"
      :session-id="shareSessionId"
      :session-title="shareSessionTitle"
    />
  </aside>
</template>

