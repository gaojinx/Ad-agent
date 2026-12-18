<script setup lang="ts">
import { computed, nextTick, onActivated, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import {
  AlarmClock,
  CopyDocument,
  Delete,
  Document,
  EditPen,
  Picture,
  Promotion,
  UserFilled,
} from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

import AnswerCard from '@/components/chat/AnswerCard.vue'
import ContextCarryCard from '@/components/chat/ContextCarryCard.vue'
import QuestionComposer from '@/components/chat/QuestionComposer.vue'
import BrandMark from '@/components/common/BrandMark.vue'
import { WELCOME_GROUPS } from '@/constants/examples'
import type { AttachmentMeta, ChatReference, QuoteRef, ThinkingMode } from '@/api/types'
import type { ChatMessage, QueuedItem } from '@/stores/chat'
import { useAuthStore } from '@/stores/auth'
import { useChatStore } from '@/stores/chat'
import { useHealthStore } from '@/stores/health'
import { useTasksStore } from '@/stores/tasks'

const store = useChatStore()
const authStore = useAuthStore()
const tasksStore = useTasksStore()
const router = useRouter()
const healthStore = useHealthStore()

/** 积分用完（超级管理员 / 单机模式不受限）：输入框上方给出明确提示，并阻止发送 */
const creditsBlocked = computed(
  () => authStore.authEnabled && authStore.loggedIn && !authStore.hasCredits,
)

/** 当前模型窗口占用，用于任务上下文条上的轻量提示 */
const contextWindowLabel = computed(() => {
  const meta = store.activeContextMeta
  if (!meta?.window) return ''
  const pct = (meta.ratio || 0) * 100
  return `上下文 ${pct < 1 ? '<1' : Math.round(pct)}%`
})
const contextWindowTip = computed(() => {
  const meta = store.activeContextMeta
  if (!meta) return ''
  const windowK = Math.round((meta.window || 0) / 1000)
  const usedK = Math.max(1, Math.round((meta.used_tokens || 0) / 1000))
  const compactNote = meta.compressed ? ' · 本轮已自动压缩' : ''
  return `模型 ${meta.model || '-'} · 约 ${usedK}K / ${windowK}K tokens · 接近预算时自动压缩旧轮次${compactNote}`
})

/** 接近窗口上限时提醒续开；上下文窗口在「设置 → AI 模型」中按模型调整。 */
const contextPressure = computed(() => {
  const meta = store.activeContextMeta
  if (!meta?.window || !store.hasMessages) return null
  const used = Math.max(0, Number(meta.used_tokens) || 0)
  const ratio = Math.max(0, Math.min(1, Number(meta.ratio) || used / meta.window || 0))
  return {
    ratio,
    percent: Math.max(1, Math.round(ratio * 100)),
    usedK: Math.max(1, Math.round(used / 1000)),
    windowK: Math.max(1, Math.round(meta.window / 1000)),
  }
})
const showContextWarning = computed(
  () => !!contextPressure.value && contextPressure.value.ratio >= 0.75 && !store.activeTask,
)
const taskContextHint = computed(() =>
  contextPressure.value && contextPressure.value.ratio >= 0.75
    ? '上下文接近上限，建议新建对话继续'
    : '已在任务上下文中，直接说「运行」「停用」或继续追问',
)
const carryingConversation = ref(false)

async function startCarryConversation(): Promise<void> {
  if (carryingConversation.value) return
  carryingConversation.value = true
  try {
    if (store.activeTask) {
      await startNewTaskConversation()
      return
    }
    const carried = await store.newConversationWithContext()
    if (carried) {
      ElMessage.success(
        store.activeContextCarry
          ? '已新建对话，并带入压缩后的上下文'
          : '上下文较短，已新建空白对话',
      )
    }
  } finally {
    carryingConversation.value = false
  }
}

/* 外部填充输入框：欢迎页文件示例 / 编辑重发 */
const prefill = ref<{ text: string; ts: number } | null>(null)
const composerRef = ref<{ focus: () => void } | null>(null)
const quoted = ref<QuoteRef | null>(null)

function fillComposer(question: string): void {
  prefill.value = { text: question, ts: Date.now() }
}

/** 任务上下文里的“新建对话”：已经是空白任务会话时不再重复创建。 */
async function startNewTaskConversation(): Promise<void> {
  const before = store.activeConversationId
  await store.newTaskConversation()
  if (store.activeConversationId === before) {
    ElMessage({ message: '当前已是新的任务对话，直接输入即可', type: 'info', duration: 1600 })
  }
}

/** 任务报告和普通回答共用同一套操作栏；重新生成时按任务 ID 重跑，而不是重发文本。 */
async function retryAnswer(message: ChatMessage): Promise<void> {
  if (!message.task) {
    store.resend(message.id)
    return
  }
  const taskId = message.task.id
  let task = tasksStore.tasks.find((item) => item.id === taskId)
  if (!task) {
    await tasksStore.load()
    task = tasksStore.tasks.find((item) => item.id === taskId)
  }
  if (!task) {
    ElMessage.error('任务不存在或已删除')
    return
  }
  message.status = 'pending'
  message.ts = Date.now()
  message.error = undefined
  message.progress = undefined
  message.requestId = undefined
  message.text = ''
  const result = await tasksStore.run(task)
  store.completeTaskRun(result.task, result)
}

/** 输入框引用随问题提交：技能走显式字段，指标/数据表/任务作为上下文提示 */
function onSubmit(
  question: string,
  attachments?: AttachmentMeta[],
  references?: ChatReference[],
  thinkingMode?: ThinkingMode,
): void {
  if (creditsBlocked.value) {
    ElMessage.warning('积分不足，请联系超级管理员分配积分')
    return
  }
  const refs = [...(references ?? [])]
  const task = store.activeTask
  if (task && !refs.some((item) => item.type === 'task') && refs.length < 6) {
    refs.push({
      type: 'task',
      label: `${task.code} ${task.name}`.slice(0, 32),
      value: task.id,
    })
  }
  const skill = refs.find((item) => item.type === 'skill')?.value
  const quote = quoted.value ?? undefined
  quoted.value = null
  void store.ask(question, attachments, { skill, references: refs, quote, thinkingMode })
}

/** 欢迎页示例点击：prefill 项只填入输入框，其余直接发送 */
function runWelcomeExample(question: string, prefillOnly?: boolean): void {
  if (prefillOnly) fillComposer(question)
  else void store.ask(question)
}

/* 排队问题：点击文字或编辑按钮进入行内编辑，Enter 保存、Esc 取消 */
const editingId = ref<string | null>(null)
const editingText = ref('')

function startEdit(item: QueuedItem): void {
  editingId.value = item.id
  editingText.value = item.text
}

function saveEdit(): void {
  if (editingId.value) store.updateQueued(editingId.value, editingText.value)
  editingId.value = null
}

function cancelEdit(): void {
  editingId.value = null
}

/* 用户消息悬浮操作 */
async function copyQuestion(message: ChatMessage): Promise<void> {
  if (!message.text) return
  try {
    await navigator.clipboard.writeText(message.text)
    ElMessage.success('问题已复制')
  } catch {
    ElMessage.error('复制失败，请手动选择文本')
  }
}

async function copyTaskCode(): Promise<void> {
  const task = store.activeTask
  if (!task) return
  try {
    await navigator.clipboard.writeText(task.code)
    ElMessage.success(`任务标识 ${task.code} 已复制`)
  } catch {
    ElMessage.error('复制失败，请手动选择任务标识')
  }
}

function quoteAnswer(payload: QuoteRef): void {
  quoted.value = payload
  composerRef.value?.focus()
}

/** 编辑重发：移除该组问答，问题回到输入框供修改后重新发送 */
function editQuestion(message: ChatMessage): void {
  const text = message.text
  if (!store.removePair(message.id)) return
  fillComposer(text)
}

function removeQuestion(message: ChatMessage): void {
  if (store.removePair(message.id)) ElMessage.success('已删除该组问答')
}

/** 把这个问题变成定时任务：草稿写入 sessionStorage（仅当前标签页），任务页打开编辑器 */
function scheduleFromQuestion(message: ChatMessage): void {
  const name = message.text.trim().slice(0, 30) || '定时分析任务'
  try {
    window.sessionStorage.setItem('ad-agent:task-draft', JSON.stringify({ name, question: message.text }))
  } catch {
    /* sessionStorage 不可用时忽略，仅跳转 */
  }
  void router.push('/tasks')
}

// 切换对话后聚焦输入框
watch(
  () => store.activeConversationId,
  () => {
    quoted.value = null
    composerRef.value?.focus()
  },
)

const scroller = ref<HTMLElement | null>(null)
const composerWrap = ref<HTMLElement | null>(null)
const composerH = ref(150)
let composerObserver: ResizeObserver | null = null
const atBottom = ref(true)

function onScroll(): void {
  const element = scroller.value
  if (!element) return
  // scroll 事件一秒能来上百次：值没变就别写响应式状态，否则每次滚动都在重算模板
  const next = element.scrollHeight - element.scrollTop - element.clientHeight < 80
  if (next !== atBottom.value) atBottom.value = next
}

let bottomFrame = 0

/** 贴底合并到下一帧：流式期间多处同时要求贴底也只量一次 scrollHeight */
function scrollToBottom(): void {
  if (bottomFrame) return
  bottomFrame = window.requestAnimationFrame(() => {
    bottomFrame = 0
    const element = scroller.value
    if (element) element.scrollTop = element.scrollHeight
  })
}

/** 「回到最新」点击时平滑滚动到底部 */
function scrollToLatest(): void {
  const element = scroller.value
  if (element) element.scrollTo({ top: element.scrollHeight, behavior: 'smooth' })
}

/** 空会话显示欢迎卡：矮屏下欢迎卡高于可视区，保持在顶部，避免自动贴底裁掉标题和首组示例 */
function scrollToWelcomeTop(): void {
  if (bottomFrame) {
    window.cancelAnimationFrame(bottomFrame)
    bottomFrame = 0
  }
  const element = scroller.value
  if (element) element.scrollTop = 0
}

function alignConversationScroll(): void {
  if (store.hasMessages) scrollToBottom()
  else scrollToWelcomeTop()
}

watch(
  () => store.messages.length,
  () => {
    atBottom.value = true
    void nextTick(alignConversationScroll)
  },
)

// 流式正文增长时，只要用户仍贴在底部就继续跟到底（不再需要手动点「回到最新」）
watch(
  () => store.messages[store.messages.length - 1]?.streamText?.length ?? 0,
  () => {
    if (atBottom.value) scrollToBottom()
  },
)

watch(
  () => store.messages.map((message) => message.status).join('|'),
  () => {
    if (atBottom.value) void nextTick(scrollToBottom)
  },
)

// 切换对话后：有消息回到最新消息，空会话回到欢迎卡顶部
watch(
  () => store.activeConversationId,
  () => {
    atBottom.value = true
    void nextTick(alignConversationScroll)
  },
)

onMounted(() => {
  void store.loadExamples()
  // 会话列表由侧栏统一同步；这里只负责把当前会话的消息补全（占位会话首次点开时为空）
  void store.hydrateConversation(store.activeConversationId)
  // 其他页面（看板异常等）跳转过来只填输入框，不自动发送
  const pending = store.takePendingPrefill()
  if (pending) fillComposer(pending)
  // 悬浮输入框高度会随多行输入 / 排队卡片变化：实时同步给正文留白，避免内容被压住
  if (composerWrap.value) {
    composerObserver = new ResizeObserver((entries) => {
      const height = Math.round(entries[0]?.borderBoxSize?.[0]?.blockSize ?? composerWrap.value?.offsetHeight ?? 0)
      if (height > 0) composerH.value = height
      // 留白随 CSS 变量更新后，再贴底，避免输入框长高时遮住最后一屏内容
      if (atBottom.value && store.hasMessages) void nextTick(scrollToBottom)
    })
    composerObserver.observe(composerWrap.value)
    composerH.value = composerWrap.value.offsetHeight
  }
  // 首次挂载时输入框高度变化会触发上面的观察回调；空会话保持欢迎卡在顶部
  if (!store.hasMessages) void nextTick(scrollToWelcomeTop)
})

onBeforeUnmount(() => {
  composerObserver?.disconnect()
  composerObserver = null
  if (bottomFrame) {
    window.cancelAnimationFrame(bottomFrame)
    bottomFrame = 0
  }
})

// KeepAlive 缓存实例后，切回本页不再触发 onMounted：这里负责恢复滚动和跨页预填
onActivated(() => {
  const pending = store.takePendingPrefill()
  if (pending) fillComposer(pending)
  atBottom.value = true
  void nextTick(alignConversationScroll)
})

// 右侧面板搜索结果点击后，滚动到对应消息并闪烁提示
watch(
  () => (store.highlight ? `${store.highlight.id}:${store.highlight.ts}` : ''),
  async (key) => {
    if (!key) return
    await nextTick()
    const id = key.slice(0, key.lastIndexOf(':'))
    const element = scroller.value?.querySelector<HTMLElement>(`[data-mid="${id}"]`)
    if (!element) return
    element.scrollIntoView({ behavior: 'smooth', block: 'center' })
    element.classList.remove('msg-flash')
    void element.offsetWidth // 重置动画
    element.classList.add('msg-flash')
    window.setTimeout(() => element.classList.remove('msg-flash'), 1700)
  },
)
</script>

<template>
  <div class="chat-view" :style="{ '--composer-h': `${composerH}px` }">
    <div v-if="showContextWarning && contextPressure" class="context-warning-wrap" aria-live="polite">
      <div class="context-warning">
        <span class="context-warning-dot" aria-hidden="true"></span>
        <div class="context-warning-copy">
          <strong>当前对话上下文已接近上限</strong>
          <p>
            已用约 {{ contextPressure.percent }}%（{{ contextPressure.usedK }}K /
            {{ contextPressure.windowK }}K tokens），新建对话会带入压缩上下文。
          </p>
        </div>
        <el-button
          class="context-warning-action"
          size="small"
          type="primary"
          :loading="carryingConversation"
          @click="startCarryConversation"
        >
          新建对话
        </el-button>
      </div>
    </div>
    <div ref="scroller" class="chat-scroll" @scroll="onScroll">
      <div class="chat-inner">
        <div v-if="store.activeTask" class="chat-task-context">
          <el-tooltip content="复制任务标识" placement="top" :show-after="0">
            <button type="button" class="chat-task-code" @click="copyTaskCode">
              {{ store.activeTask.code }}
            </button>
          </el-tooltip>
          <span class="chat-task-name" :title="store.activeTask.name">
            {{ store.activeTask.name }}
          </span>
          <span class="chat-task-hint" :class="{ warn: contextPressure && contextPressure.ratio >= 0.75 }">
            {{ taskContextHint }}
          </span>
          <el-tooltip v-if="contextWindowLabel" :content="contextWindowTip" placement="top">
            <span class="chat-task-window">{{ contextWindowLabel }}</span>
          </el-tooltip>
          <button type="button" class="chat-task-exit" @click="startNewTaskConversation">
            新建对话
          </button>
        </div>

        <ContextCarryCard
          v-if="store.activeContextCarry"
          :summary="store.activeContextCarry.summary"
          :count="store.activeContextCarry.count"
          :from="store.activeContextCarry.from"
          :model="store.activeContextCarry.model"
          :compressed="store.activeContextCarry.compressed"
        />
        <p v-if="store.activeContextCarry && !store.hasMessages" class="context-carry-hint">
          上下文已接手，直接输入下一个问题。
        </p>

        <el-alert
          v-if="healthStore.loaded && !healthStore.llmReady"
          class="mode-banner"
          type="warning"
          :closable="false"
          show-icon
          title="当前为模板模式：未配置模型 API Key，只能回答有限的固定问法"
        >
          <el-button
            v-if="authStore.isSuperAdmin || !authStore.authEnabled"
            text
            type="primary"
            @click="router.push('/settings/ai-data?tab=model')"
          >
            去配置模型
          </el-button>
          <span v-else class="muted">请联系超级管理员配置模型</span>
        </el-alert>

        <section
          v-if="!store.hasMessages && !store.activeContextCarry && !store.activeHydrating"
          class="welcome"
        >
          <div class="welcome-card">
            <div class="welcome-badge">NL2SQL · 安全执行</div>
            <h1>问一句话，拿到投放日报</h1>
            <p>
              直接问，例如「昨天哪个计划线索成本超标了」。
            </p>
            <div class="welcome-groups">
              <div v-for="group in WELCOME_GROUPS" :key="group.title" class="welcome-group">
                <p class="welcome-group-title">{{ group.title }}</p>
                <div class="tag-row">
                  <el-tag
                    v-for="item in group.items"
                    :key="item.question"
                    class="example-tag"
                    :class="{ prefill: item.prefill }"
                    effect="plain"
                    round
                    @click="runWelcomeExample(item.question, item.prefill)"
                  >
                    {{ item.label }}
                  </el-tag>
                </div>
              </div>
            </div>
            <div class="capability">
              <span>安全 SQL</span>
              <span>结果校验</span>
              <span>异常识别</span>
              <span>链路追踪</span>
            </div>
          </div>
        </section>

        <section
          v-else-if="store.activeHydrating && !store.hasMessages"
          class="history-loading"
          aria-live="polite"
        >
          <span class="history-loading-dots" aria-hidden="true"><i></i><i></i><i></i></span>
          <span>正在加载历史消息…</span>
        </section>

        <div
          v-for="message in store.messages"
          :key="message.id"
          class="message-row"
          :class="message.role"
          :data-mid="message.id"
        >
          <div v-if="message.role === 'user'" class="user-bubble-wrap">
            <div class="user-bubble">
              <span
                v-if="message.thinkingMode === 'deep' || message.thinkingMode === 'auto'"
                class="bubble-mode"
              >
                {{ message.thinkingMode === 'auto' ? '自动' : '深度思考' }}
              </span>
              <div v-if="message.quote" class="bubble-quote" :title="message.quote.text">
                <span class="bubble-quote-label">引用</span>
                <span class="bubble-quote-text">{{ message.quote.label }}</span>
              </div>
              <span v-if="message.text" class="bubble-text">{{ message.text }}</span>
              <div v-if="message.attachments?.length" class="bubble-attach">
                <span
                  v-for="item in message.attachments"
                  :key="item.id"
                  class="bubble-file"
                  :title="item.name"
                >
                  <img v-if="item.preview_url" :src="item.preview_url" class="bubble-thumb" alt="" />
                  <el-icon v-else :size="14">
                    <Picture v-if="item.kind === 'image'" />
                    <Document v-else />
                  </el-icon>
                  <span class="bubble-file-name">{{ item.name }}</span>
                </span>
              </div>
            </div>
            <div v-if="!message.taskPrompt" class="bubble-actions">
              <el-tooltip content="复制问题" placement="top" :show-after="0" :hide-after="0">
                <button type="button" aria-label="复制问题" @click="copyQuestion(message)">
                  <el-icon :size="13"><CopyDocument /></el-icon>
                </button>
              </el-tooltip>
              <el-tooltip content="编辑后重发" placement="top" :show-after="0" :hide-after="0">
                <button type="button" aria-label="编辑后重发" @click="editQuestion(message)">
                  <el-icon :size="13"><EditPen /></el-icon>
                </button>
              </el-tooltip>
              <el-tooltip content="设为定时任务" placement="top" :show-after="0" :hide-after="0">
                <button type="button" aria-label="设为定时任务" @click="scheduleFromQuestion(message)">
                  <el-icon :size="13"><AlarmClock /></el-icon>
                </button>
              </el-tooltip>
              <el-tooltip content="删除这组问答" placement="top" :show-after="0" :hide-after="0">
                <button type="button" class="danger" aria-label="删除这组问答" @click="removeQuestion(message)">
                  <el-icon :size="13"><Delete /></el-icon>
                </button>
              </el-tooltip>
            </div>
          </div>
          <div v-if="message.role === 'user'" class="user-avatar" aria-hidden="true">
            <el-icon :size="17"><UserFilled /></el-icon>
          </div>
          <template v-else>
            <div class="ai-avatar" aria-hidden="true">
              <BrandMark :size="32" decorative />
            </div>
            <AnswerCard
              :message="message"
              @retry="retryAnswer(message)"
              @ask="store.ask"
              @drill="fillComposer"
              @quote="quoteAnswer"
              @stop="store.stop(message.id)"
            />
          </template>
        </div>
      </div>
    </div>

    <div ref="composerWrap" class="composer-wrap" data-tour="chat-composer">
      <!-- 回到最新：跟随输入框顶部，不遮挡正文 -->
      <Transition name="fade-up">
        <el-button v-if="!atBottom" class="back-latest" round @click="scrollToLatest">
          回到最新
        </el-button>
      </Transition>

      <!-- 排队中的问题：停留在输入框上方，可编辑 / 直接发送 / 删除 -->
      <TransitionGroup name="queue" tag="div" class="queue-list">
        <div v-for="item in store.queue" :key="item.id" class="queue-card">
          <template v-if="editingId === item.id">
            <el-input
              v-model="editingText"
              type="textarea"
              :autosize="{ minRows: 1, maxRows: 4 }"
              maxlength="500"
              class="queue-edit-input"
              @keydown.enter.exact.prevent="saveEdit"
              @keydown.esc.prevent="cancelEdit"
            />
            <div class="queue-edit-hint">Enter 保存 · Esc 取消</div>
          </template>
          <template v-else>
            <span class="queue-tag">排队中</span>
            <span class="queue-text" title="点击编辑" @click="startEdit(item)">{{ item.text }}</span>
            <div class="queue-actions">
              <el-tooltip content="编辑" placement="top" :show-after="0" :hide-after="0">
                <button class="queue-btn" aria-label="编辑" @click="startEdit(item)">
                  <el-icon :size="14"><EditPen /></el-icon>
                </button>
              </el-tooltip>
              <el-tooltip content="直接发送" placement="top" :show-after="0" :hide-after="0">
                <button class="queue-btn primary" aria-label="直接发送" @click="store.sendQueuedNow(item.id)">
                  <el-icon :size="14"><Promotion /></el-icon>
                </button>
              </el-tooltip>
              <el-tooltip content="删除" placement="top" :show-after="0" :hide-after="0">
                <button class="queue-btn danger" aria-label="删除" @click="store.removeQueued(item.id)">
                  <el-icon :size="14"><Delete /></el-icon>
                </button>
              </el-tooltip>
            </div>
          </template>
        </div>
      </TransitionGroup>

      <!-- 积分用完：提示且拦截发送（最终以后端 402 为准） -->
      <div v-if="creditsBlocked" class="credits-blocked-banner" role="alert">
        <span class="credits-blocked-icon">!</span>
        <div class="credits-blocked-text">
          <strong>积分已用完，暂时无法使用 AI</strong>
          <span>当前账号的可用积分为 0，请联系超级管理员在「用户与积分」中分配积分后再继续。</span>
        </div>
      </div>

      <QuestionComposer
        ref="composerRef"
        :loading="store.loading"
        :prefill="prefill"
        :quote="quoted"
        @remove-quote="quoted = null"
        @submit="onSubmit"
      />
    </div>
  </div>
</template>
